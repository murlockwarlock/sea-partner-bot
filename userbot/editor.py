"""
Userbot (Pyrogram) — редактирование постов в Telegram-канале.

Поддерживает:
- Текстовые посты (edit_message_text с parse_mode HTML)
- Медиа-посты — редактирует caption первого сообщения (edit_message_caption)
- HTML-форматирование в шапке/подвале (b, i, a, code, emoji)
"""

import json
import html as html_lib
import logging
import re
import time
from html.parser import HTMLParser
from dataclasses import dataclass
from datetime import date

from pyrogram import Client
from pyrogram.enums import ParseMode
from pyrogram.errors import (
    FloodWait, MessageNotModified, ChatWriteForbidden,
    MessageIdInvalid, PeerIdInvalid, RPCError
)
import asyncio

from database.models import Package, Partner, ChannelPost, SessionLocal
from database import crud
from bot.utils import get_pyrogram_proxy

logger = logging.getLogger(__name__)

DEFAULT_PARTNER_TEMPLATE = "{emoji}{username}\nID {id} с {date} {text}"
EDIT_POST_TIMEOUT = 25
TELEGRAM_TEXT_LIMIT = 4096
# Активный userbot Premium: Telegram разрешает caption до 2048 символов.
TELEGRAM_PREMIUM_CAPTION_LIMIT = 2048

_client: Client | None = None
_post_updates_lock = asyncio.Lock()
_post_update_alerted_at: dict[tuple[tuple[str, int], ...], float] = {}
POST_UPDATE_ALERT_COOLDOWN = 600


@dataclass
class PostUpdateResult:
    channel_id: str
    message_id: int
    ok: bool
    reason: str


class _TelegramHTMLTextParser(HTMLParser):
    """Извлекает видимый текст, длину которого ограничивает Telegram."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _telegram_text_length(text: str) -> int:
    """Длина распарсенного HTML в UTF-16 code units, как в Telegram API."""
    parser = _TelegramHTMLTextParser()
    parser.feed(text)
    parser.close()
    visible = "".join(parser.parts)
    return len(visible.encode("utf-16-le")) // 2


async def _notify_post_update_failure(package: Package,
                                      channel_posts: list[ChannelPost],
                                      reason: str) -> None:
    """Сообщает в лог-чат о реальной проблеме обновления без спама дублями."""
    post_keys = tuple(sorted({(post.channel_id, post.message_id) for post in channel_posts}))
    now = time.monotonic()
    if now - _post_update_alerted_at.get(post_keys, 0) < POST_UPDATE_ALERT_COOLDOWN:
        return
    _post_update_alerted_at[post_keys] = now
    try:
        from aiogram import Bot
        from bot.utils import notify_log_chat
        from config import BOT_TOKEN, SUPER_ADMIN_IDS

        if not BOT_TOKEN:
            logger.error("Не отправили тревогу об обновлении поста: BOT_TOKEN не задан")
            return
        post_refs = html_lib.escape(
            ", ".join(f"{channel_id}/{message_id}" for channel_id, message_id in post_keys)
        )
        alert_text = (
            "🚨 <b>Не обновлён список партнёров</b>\n"
            f"Пакет: <b>{html_lib.escape(package.name)}</b>\n"
            f"Пост: <code>{post_refs}</code>\n"
            f"Причина: {html_lib.escape(reason)}\n\n"
            "Список в Telegram не менялся: ни один партнёр не был сокращён. "
            "Нужно привязать пост-продолжение либо заменить медиа-пост текстовым."
        )
        bot = Bot(BOT_TOKEN)
        try:
            delivered = await notify_log_chat(bot, alert_text)
            if not delivered:
                for admin_id in SUPER_ADMIN_IDS:
                    await bot.send_message(admin_id, alert_text, parse_mode=ParseMode.HTML)
        finally:
            await bot.session.close()
    except Exception:
        logger.exception("Не удалось отправить тревогу об обновлении поста")


def get_client() -> Client:
    global _client
    db = SessionLocal()
    try:
        acc = crud.get_active_account(db)
        if not acc:
            raise RuntimeError("❌ Нет активного аккаунта (Userbot) в базе данных.")
            
        if _client is None or _client.name != acc.session_name:
            _client = Client(
                name=acc.session_name,
                api_id=acc.api_id,
                api_hash=acc.api_hash,
                session_string=acc.session_string,
                in_memory=True,
                proxy=get_pyrogram_proxy()
            )
        return _client
    finally:
        db.close()


async def _ensure_client():
    client = get_client()
    if not client.is_connected:
        await client.start()
    return client


def format_partner_line(partner: Partner, template: str | None = None,
                        package_auto_text: str = "") -> str:
    """
    Форматирует строку партнёра по шаблону.
    Переменные: {username}, {id}, {date}, {emoji}, {text}
    Если у партнёра нет telegram_id — строки с {id} удаляются из шаблона.
    Если нет ни username ни display_name — строки с {username} удаляются.
    """
    raw_username = (partner.username or "").lstrip("@")
    display_name = (getattr(partner, "display_name", None) or "").strip()
    has_username = bool(raw_username or display_name)
    if display_name and (not raw_username or raw_username.isdigit()):
        username = html_lib.escape(display_name)
    elif raw_username:
        username = f"@{html_lib.escape(raw_username)}"
    else:
        username = ""
    date_str = partner.start_date.strftime("%m.%Y")
    premium_emoji = (getattr(partner, "premium_emoji", None) or "").strip()
    custom_text = (getattr(partner, "custom_text", None) or "").strip()
    package_auto_text = package_auto_text.strip()
    if getattr(partner, "is_bold", False) and username:
        username = f"<b>{username}</b>"

    if template is None:
        template = DEFAULT_PARTNER_TEMPLATE

    result = template
    has_emoji_placeholder = "{emoji}" in result
    has_text_placeholder = "{text}" in result
    if package_auto_text and username:
        username = f"{package_auto_text} {username}"
    if premium_emoji and not has_emoji_placeholder:
        username = f"{premium_emoji} {username}"
    if custom_text and not has_text_placeholder:
        date_str = f"{date_str} {custom_text}"

    values = {
        "username": username,
        "date": date_str,
        "emoji": f"{premium_emoji} " if premium_emoji else "",
        "text": custom_text,
    }
    if partner.telegram_id:
        result = result.format(id=partner.telegram_id, **values)
    else:
        result = result.replace("ID {id} с ", "с ").replace("{id}", "")
        result = result.format(**values)

    if not has_username:
        result = re.sub(r"[^\S\n]*\{username\}[^\S\n]*", "", result)
        result = re.sub(r"[^\S\n]*\n[^\S\n]*", "\n", result)

    lines = [re.sub(r"\s+", " ", line).strip() for line in result.split("\n")]
    lines = [line for line in lines if line]
    return "\n".join(lines)


def _custom_emoji_for_pyrogram(text: str) -> str:
    return text.replace("<tg-emoji emoji-id=", "<emoji id=").replace(
        "</tg-emoji>", "</emoji>"
    )


def _prepare_template_text(package: Package, for_aiogram: bool,
                           location_id: int | None = None) -> tuple[str, str, str, str | None]:
    """Возвращает header, middle, footer и partner_line_template.

    Шаблон/шапка/подвал хранятся на посте (Location). Для реального
    Telegram-поста используется его location_id; первая привязка пакета
    остаётся fallback для предпросмотра без конкретного поста.
    """
    loc_header = ""
    loc_middle = ""
    loc_footer = ""
    loc_partner_template: str | None = None
    db = SessionLocal()
    try:
        loc = db.get(crud.Location, location_id) if location_id is not None else None
        if loc is None:
            first_link = (
                db.query(crud.PackageLocation)
                .filter(crud.PackageLocation.package_id == package.id)
                .order_by(crud.PackageLocation.position, crud.PackageLocation.id)
                .first()
            )
            loc = db.get(crud.Location, first_link.location_id) if first_link is not None else None
        if loc is not None:
            h = getattr(loc, 'header_text', None)
            f = getattr(loc, 'footer_text', None)
            m = getattr(loc, 'middle_text', None)
            if isinstance(h, str):
                loc_header = h
            if isinstance(f, str):
                loc_footer = f
            if isinstance(m, str):
                loc_middle = m
            v = getattr(loc, 'partner_line_template', None)
            if isinstance(v, str):
                loc_partner_template = v
    finally:
        db.close()
    header = (loc_header or getattr(package, 'header_text', None) or "").strip()
    middle = (loc_middle or getattr(package, 'middle_text', None) or "").strip()
    footer = (loc_footer or getattr(package, 'footer_text', None) or "").strip()

    if not for_aiogram:
        header = header.replace("<tg-emoji emoji-id=", "<emoji id=").replace("</tg-emoji>", "</emoji>")
        middle = middle.replace("<tg-emoji emoji-id=", "<emoji id=").replace("</tg-emoji>", "</emoji>")
        footer = footer.replace("<tg-emoji emoji-id=", "<emoji id=").replace("</tg-emoji>", "</emoji>")
    return header, middle, footer, loc_partner_template


def _compose_post_text(header: str, long_term_lines: list[str],
                       middle: str, new_lines: list[str], footer: str) -> str:
    sections: list[str] = []
    if header:
        sections.append(header)
    if long_term_lines:
        sections.append("\n".join(long_term_lines))
    if new_lines:
        if sections:
            sections.append("")
        if middle:
            sections.append(middle)
        sections.append("\n".join(new_lines))
    if footer:
        if sections:
            sections.append("")
        sections.append(footer)
    return "\n".join(sections) or "Список пуст."


def _partner_groups(partners: list[Partner], template: str,
                    package_auto_text: str = "") -> tuple[list[str], list[str]]:
    long_term = sorted(
        (p for p in partners if p.is_long_term),
        key=lambda p: (p.position, p.id),
    )
    new = sorted(
        (p for p in partners if not p.is_long_term),
        key=lambda p: (p.position, p.id),
    )
    return (
        [format_partner_line(p, template, package_auto_text) for p in long_term],
        [format_partner_line(p, template, package_auto_text) for p in new],
    )


def _combined_post_parts(post_packages: list[Package], location_id: int | None = None):
    if not post_packages:
        return "", "", "", [], []

    header = ""
    middle = ""
    footer = ""
    long_term_rows = []
    new_rows = []
    for package in post_packages:
        pkg_header, pkg_middle, pkg_footer, loc_pt = _prepare_template_text(
            package, for_aiogram=False, location_id=location_id
        )
        if not header and pkg_header:
            header = pkg_header
        if not footer and pkg_footer:
            footer = pkg_footer
        if not middle and pkg_middle:
            middle = pkg_middle

        pt = loc_pt or getattr(package, "partner_line_template", None)
        partner_template = pt if (isinstance(pt, str) and pt) else DEFAULT_PARTNER_TEMPLATE
        pkg_auto_text = (getattr(package, "auto_text", None) or "").strip()
        active_partners = [
            p for p in package.partners
            if p.is_active and not p.is_hidden and p.is_source_present
        ]
        long_term_rows.extend(
            (p.position, p.id, format_partner_line(p, partner_template, pkg_auto_text))
            for p in active_partners if p.is_long_term
        )
        new_rows.extend(
            (p.position, p.id, format_partner_line(p, partner_template, pkg_auto_text))
            for p in active_partners if not p.is_long_term
        )

    long_term_lines = [line for _, _, line in sorted(long_term_rows)]
    new_lines = [line for _, _, line in sorted(new_rows)]
    return header, middle, footer, long_term_lines, new_lines


def _compose_combined_post_text(post_packages: list[Package],
                                location_id: int | None = None,
                                text_limit: int = TELEGRAM_TEXT_LIMIT) -> str:
    if not post_packages:
        return "Список пуст."
    header, middle, footer, long_term_lines, new_lines = _combined_post_parts(
        post_packages, location_id
    )
    text = _custom_emoji_for_pyrogram(
        _compose_post_text(header, long_term_lines, middle, new_lines, footer)
    )
    text_length = _telegram_text_length(text)
    if text_length > text_limit:
        raise ValueError(
            f"Общий пост '{post_packages[0].name}' требует {text_length} символов, лимит {text_limit}"
        )
    return text


def _split_combined_post_texts(post_packages: list[Package],
                               location_id: int | None,
                               text_limits: list[int]) -> list[str]:
    """Делит общий список между постами без потери партнёров и без повторов шапки/подвала."""
    if not post_packages:
        return ["Список пуст."] * len(text_limits)
    header, middle, footer, long_lines, new_lines = _combined_post_parts(
        post_packages, location_id
    )
    partner_items = (
        [(True, line) for line in long_lines]
        + [(False, line) for line in new_lines]
    )

    def try_split(used_count: int) -> list[str] | None:
        chunks: list[list[tuple[bool, str]]] = [[] for _ in range(used_count)]
        part = 0

        def render(index: int, items: list[tuple[bool, str]]) -> str:
            long = [line for is_long, line in items if is_long]
            new = [line for is_long, line in items if not is_long]
            return _custom_emoji_for_pyrogram(_compose_post_text(
                header if index == 0 else "",
                long,
                middle if new else "",
                new,
                footer if index == used_count - 1 else "",
            ))

        for item in partner_items:
            while part < used_count:
                candidate = chunks[part] + [item]
                if _telegram_text_length(render(part, candidate)) <= text_limits[part]:
                    chunks[part].append(item)
                    break
                part += 1
            if part == used_count:
                return None

        texts = [render(index, chunk) for index, chunk in enumerate(chunks)]
        if any(_telegram_text_length(text) > limit
               for text, limit in zip(texts, text_limits)):
            return None
        return texts

    for used_count in range(1, len(text_limits) + 1):
        texts = try_split(used_count)
        if texts is not None:
            return texts + ["Продолжение списка не требуется."] * (
                len(text_limits) - used_count
            )
    raise ValueError("Не хватает привязанных постов для полного списка партнёров")


def _build_text_for_channel_post(default_package: Package, cp: ChannelPost, fallback_text: str,
                                 text_limit: int = TELEGRAM_TEXT_LIMIT) -> str:
    db = SessionLocal()
    try:
        linked_posts = (
            db.query(ChannelPost)
            .filter(ChannelPost.channel_id == cp.channel_id, ChannelPost.message_id == cp.message_id)
            .order_by(ChannelPost.id)
            .all()
        )
        package_ids = [post.package_id for post in linked_posts]
        if len(set(package_ids)) <= 1 and cp.location_id is None:
            return fallback_text
        packages = (
            db.query(Package)
            .filter(Package.id.in_(package_ids))
            .order_by(Package.position, Package.id)
            .all()
        )
        return _compose_combined_post_text(
            packages, location_id=cp.location_id, text_limit=text_limit
        )
    finally:
        db.close()


def _texts_for_channel_posts(channel_posts: list[ChannelPost]) -> list[str]:
    """Рендерит связанные посты как единый список без потери партнёров.

    У сообщений-продолжений один и тот же набор Package. Шапка остаётся в
    первом сообщении, подвал — в последнем; строки партнёров распределяются
    между ними с учётом лимита caption/text каждого сообщения.
    """
    db = SessionLocal()
    try:
        # Один Telegram-пост имеет по одной ChannelPost-записи на каждый
        # пакет. Для рендера это всё равно одно сообщение, не несколько
        # продолжений списка.
        unique_posts = {
            (cp.channel_id, cp.message_id): cp for cp in channel_posts
        }
        linked_ids: dict[tuple[str, int], tuple[int, ...]] = {}
        groups: dict[tuple[str, str, int | None], list[ChannelPost]] = {}
        for cp in unique_posts.values():
            post_key = (cp.channel_id, cp.message_id)
            package_ids = linked_ids.get(post_key)
            if package_ids is None:
                package_ids = tuple(sorted({row.package_id for row in (
                    db.query(ChannelPost)
                    .filter(ChannelPost.channel_id == cp.channel_id,
                            ChannelPost.message_id == cp.message_id)
                    .all()
                )}))
                linked_ids[post_key] = package_ids
            identity = (
                f"group:{cp.continuation_group_id}"
                if cp.continuation_group_id
                else f"packages:{','.join(map(str, package_ids))}"
            )
            groups.setdefault((cp.channel_id, identity, cp.location_id), []).append(cp)

        rendered: dict[tuple[str, int], str] = {}
        for (_, _, location_id), posts in groups.items():
            package_sets = {
                linked_ids[(post.channel_id, post.message_id)] for post in posts
            }
            if len(package_sets) != 1:
                raise ValueError("У постов-продолжений различаются привязанные пакеты")
            package_ids = next(iter(package_sets))
            packages = (
                db.query(Package)
                .filter(Package.id.in_(package_ids))
                .order_by(Package.position, Package.id)
                .all()
            )
            posts.sort(key=lambda post: (post.part_order, post.message_id))
            limits = [TELEGRAM_PREMIUM_CAPTION_LIMIT if post.has_media else TELEGRAM_TEXT_LIMIT
                      for post in posts]
            if len(posts) == 1:
                texts = [_compose_combined_post_text(
                    packages, location_id=location_id, text_limit=limits[0]
                )]
            else:
                texts = _split_combined_post_texts(packages, location_id, limits)
            rendered.update({(post.channel_id, post.message_id): text
                             for post, text in zip(posts, texts)})
        return [rendered[(cp.channel_id, cp.message_id)] for cp in channel_posts]
    finally:
        db.close()


def _expand_continuation_posts(channel_posts: list[ChannelPost]) -> list[ChannelPost]:
    """Добавляет сообщения-продолжения с тем же набором пакетов.

    Обновление часто запускается по одной ChannelPost-записи. Для общего
    списка этого недостаточно: надо отредактировать все его продолжения.
    """
    db = SessionLocal()
    try:
        expanded: dict[tuple[str, int], ChannelPost] = {
            (cp.channel_id, cp.message_id): cp for cp in channel_posts
        }
        checked: set[tuple[str, str, int | None]] = set()
        for cp in list(expanded.values()):
            linked_ids = tuple(sorted({row.package_id for row in (
                db.query(ChannelPost)
                .filter(ChannelPost.channel_id == cp.channel_id,
                        ChannelPost.message_id == cp.message_id)
                .all()
            )}))
            identity = (
                f"group:{cp.continuation_group_id}"
                if cp.continuation_group_id
                else f"packages:{','.join(map(str, linked_ids))}"
            )
            group_key = (cp.channel_id, identity, cp.location_id)
            if group_key in checked:
                continue
            checked.add(group_key)
            candidates_query = db.query(ChannelPost).filter(
                ChannelPost.location_id == cp.location_id,
                ChannelPost.channel_id == cp.channel_id,
            )
            if cp.continuation_group_id:
                candidates_query = candidates_query.filter(
                    ChannelPost.continuation_group_id == cp.continuation_group_id
                )
            candidates = candidates_query.all() if cp.location_id is not None else []
            by_message: dict[tuple[str, int], list[ChannelPost]] = {}
            for candidate in candidates:
                by_message.setdefault(
                    (candidate.channel_id, candidate.message_id), []
                ).append(candidate)
            for message_key, rows in by_message.items():
                same_explicit_group = bool(cp.continuation_group_id)
                same_legacy_packages = (
                    tuple(sorted({row.package_id for row in rows})) == linked_ids
                )
                if same_explicit_group or same_legacy_packages:
                    expanded.setdefault(message_key, rows[0])
        return sorted(expanded.values(), key=lambda post: (post.channel_id, post.message_id))
    finally:
        db.close()


def _truncate_post_text(package: Package, text: str,
                        text_limit: int = TELEGRAM_TEXT_LIMIT) -> str:
    if len(text) > text_limit:
        logger.warning(
            f"Пост пакета '{package.name}' превышает {text_limit} символов ({len(text)}). Обрезаем."
        )
        text = text[:text_limit - 3] + "..."
    return text


def build_post_text(package: Package, active_partners: list[Partner], for_aiogram: bool = False,
                    text_limit: int = TELEGRAM_TEXT_LIMIT) -> str:
    """
    Собирает текст поста:
      [header_text — HTML доверенный]
      [список партнёров — plain text]
      [footer_text — HTML доверенный]

    Итоговый текст передаётся Telegram с parse_mode=HTML.
    """
    header, middle, footer, loc_pt = _prepare_template_text(package, for_aiogram)

    pt = loc_pt or getattr(package, "partner_line_template", None)
    partner_template = pt if (isinstance(pt, str) and pt) else DEFAULT_PARTNER_TEMPLATE
    pkg_auto_text = (getattr(package, "auto_text", None) or "").strip()
    visible_partners = [p for p in active_partners if not p.is_hidden]
    long_term_lines, new_lines = _partner_groups(visible_partners, partner_template, pkg_auto_text)
    text = _compose_post_text(header, long_term_lines, middle, new_lines, footer)
    if not for_aiogram:
        text = _custom_emoji_for_pyrogram(text)
    return _truncate_post_text(package, text, text_limit)


def build_post_texts_for_posts(package: Package, active_partners: list[Partner],
                               post_count: int, for_aiogram: bool = False,
                               text_limit: int = TELEGRAM_TEXT_LIMIT) -> list[str]:
    """Возвращает текст для каждого привязанного поста, разбивая партнёров по лимиту Telegram."""
    post_count = max(1, post_count)
    header, middle, footer, loc_pt = _prepare_template_text(package, for_aiogram)
    pt = loc_pt or getattr(package, "partner_line_template", None)
    partner_template = pt if (isinstance(pt, str) and pt) else DEFAULT_PARTNER_TEMPLATE
    pkg_auto_text = (getattr(package, "auto_text", None) or "").strip()
    visible_partners = [p for p in active_partners if not p.is_hidden]
    long_term_lines, new_lines = _partner_groups(visible_partners, partner_template, pkg_auto_text)
    partner_lines = (
        [(True, line) for line in long_term_lines]
        + [(False, line) for line in new_lines]
    )
    full_text = _compose_post_text(header, long_term_lines, middle, new_lines, footer)
    if not for_aiogram:
        full_text = _custom_emoji_for_pyrogram(full_text)
    if post_count == 1 or len(full_text) <= text_limit:
        return [_truncate_post_text(package, full_text, text_limit)] * post_count

    chunks: list[list[tuple[bool, str]]] = [[]]
    for group_is_long_term, line in partner_lines:
        candidate = chunks[-1] + [(group_is_long_term, line)]
        candidate_long = [item for is_long, item in candidate if is_long]
        candidate_new = [item for is_long, item in candidate if not is_long]
        if (len(_compose_post_text(
                header, candidate_long, middle, candidate_new, footer
        )) <= text_limit
                or not chunks[-1]):
            chunks[-1].append((group_is_long_term, line))
            continue
        if len(chunks) < post_count:
            chunks.append([(group_is_long_term, line)])
        else:
            chunks[-1].append((group_is_long_term, line))

    texts = []
    for chunk in chunks:
        chunk_long = [line for is_long, line in chunk if is_long]
        chunk_new = [line for is_long, line in chunk if not is_long]
        text = _compose_post_text(header, chunk_long, middle, chunk_new, footer)
        if not for_aiogram:
            text = _custom_emoji_for_pyrogram(text)
        texts.append(_truncate_post_text(package, text, text_limit))
    while len(texts) < post_count:
        text = _compose_post_text(header, [], middle, [], footer)
        texts.append(_custom_emoji_for_pyrogram(text) if not for_aiogram else text)
    if len(chunks) > post_count:
        logger.warning(f"Для пакета '{package.name}' не хватило привязанных постов для полного списка.")
    return texts[:post_count]


async def _edit_post_with_client(client: Client, channel_id: str, message_id: int,
                                 text: str, has_media: bool = False) -> PostUpdateResult:
    """Редактирует пост открытым Pyrogram client. parse_mode=HTML."""
    try:
        async def do_edit():
            if has_media:
                await client.edit_message_caption(
                    chat_id=channel_id,
                    message_id=message_id,
                    caption=text,
                    parse_mode=ParseMode.HTML,
                )
            else:
                await client.edit_message_text(
                    chat_id=channel_id,
                    message_id=message_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                )

        await asyncio.wait_for(do_edit(), timeout=EDIT_POST_TIMEOUT)
        logger.info(f"✅ Пост обновлён: {channel_id}/{message_id}")
        return PostUpdateResult(channel_id, message_id, True, "обновлён")

    except MessageNotModified:
        logger.info(f"Пост не изменился: {channel_id}/{message_id}")
        return PostUpdateResult(channel_id, message_id, True, "без изменений")
    except FloodWait as e:
        logger.warning(f"FloodWait {e.value}s")
        await asyncio.sleep(e.value)
        return await _edit_post_with_client(client, channel_id, message_id, text, has_media)
    except asyncio.TimeoutError:
        logger.warning(f"⚠️ Таймаут обновления поста: {channel_id}/{message_id}")
        return PostUpdateResult(channel_id, message_id, False, "таймаут обновления")
    except ChatWriteForbidden:
        logger.warning(f"⚠️ Нет прав на запись: {channel_id}")
        return PostUpdateResult(channel_id, message_id, False, "нет прав на запись")
    except MessageIdInvalid:
        logger.warning(f"⚠️ Неверный message_id={message_id} канал={channel_id}")
        return PostUpdateResult(channel_id, message_id, False, "неверный message_id")
    except PeerIdInvalid:
        logger.warning(f"⚠️ Канал недоступен (не добавлен userbot): {channel_id}")
        return PostUpdateResult(channel_id, message_id, False, "канал недоступен для userbot")
    except RPCError as e:
        logger.error(f"❌ RPC: {e}")
        return PostUpdateResult(channel_id, message_id, False, f"RPC: {e}")


async def edit_post(channel_id: str, message_id: int, text: str,
                    has_media: bool = False) -> bool:
    """Редактирует один пост в отдельной Pyrogram-сессии."""
    try:
        client = await _ensure_client()
        result = await _edit_post_with_client(client, channel_id, message_id, text, has_media)
        return result.ok
    except asyncio.TimeoutError:
        logger.warning(f"⚠️ Таймаут подключения userbot: {channel_id}/{message_id}")
        return False


async def get_post_info(channel_id: str, message_id: int) -> dict | None:
    """
    Получает информацию о посте через userbot.
    Возвращает словарь с данными или None при ошибке.
    """
    try:
        client = await _ensure_client()
        msg = await client.get_messages(chat_id=channel_id, message_ids=message_id)
        if not msg:
            return None
        return {
            "id": msg.id,
            "date": msg.date,
            "text": msg.text or msg.caption or "",
            "has_media": msg.media is not None,
            "media_type": str(msg.media) if msg.media else None,
            "views": getattr(msg, "views", None),
            "forwards": getattr(msg, "forwards", None),
            "reactions": getattr(msg, "reactions", None),
            "edit_date": msg.edit_date,
            }
    except RPCError as e:
        logger.error(f"❌ get_post_info: {e}")
        return None


async def update_package_posts(package: Package, channel_posts: list[ChannelPost]) -> tuple[int, int]:
    """Обновляет все посты привязанные к пакету. Возвращает (успешно, ошибок)."""
    results = await update_package_posts_detailed(package, channel_posts)
    ok = sum(1 for result in results if result.ok)
    fail = len(results) - ok
    return ok, fail


async def update_package_posts_detailed(package: Package, channel_posts: list[ChannelPost]) -> list[PostUpdateResult]:
    """Обновляет посты пакета и возвращает результат по каждому посту."""
    if not channel_posts:
        return []

    # Планировщик, PG-синхронизация и админские действия могут сработать
    # одновременно. Сериализуем полный снимок+рендер+edit внутри процесса.
    async with _post_updates_lock:
        return await _update_package_posts_detailed_unlocked(package, channel_posts)


async def _update_package_posts_detailed_unlocked(
        package: Package, channel_posts: list[ChannelPost]) -> list[PostUpdateResult]:

    channel_posts = _expand_continuation_posts(channel_posts)

    try:
        texts = _texts_for_channel_posts(channel_posts)
    except ValueError as exc:
        logger.error("Не обновили посты пакета '%s': %s", package.name, exc)
        await _notify_post_update_failure(package, channel_posts, str(exc))
        return [PostUpdateResult(
            cp.channel_id, cp.message_id, False, str(exc)
        ) for cp in channel_posts]

    results: list[PostUpdateResult] = []
    try:
        client = await _ensure_client()
        for cp, text in zip(channel_posts, texts):
            result = await _edit_post_with_client(
                client, cp.channel_id, cp.message_id, text, has_media=cp.has_media
            )
            results.append(result)
            await asyncio.sleep(0.2)
    except asyncio.TimeoutError:
        logger.warning(f"⚠️ Таймаут подключения userbot для пакета '{package.name}'")
        processed = {(r.channel_id, r.message_id) for r in results}
        for cp in channel_posts:
            if (cp.channel_id, cp.message_id) not in processed:
                results.append(PostUpdateResult(
                    cp.channel_id, cp.message_id, False, "таймаут подключения userbot"
                ))
    failed = [result for result in results if not result.ok]
    if failed:
        await _notify_post_update_failure(
            package, channel_posts,
            "; ".join(sorted({result.reason for result in failed}))
        )
    return results
