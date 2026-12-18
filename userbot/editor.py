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
    MessageIdInvalid, PeerIdInvalid, DocumentInvalid, RPCError
)
import asyncio

from database.models import Package, Partner, ChannelPost, SessionLocal
from database import crud
from bot.utils import get_pyrogram_proxy
from userbot.custom_emoji import (
    CustomEmojiRef,
    CustomEmojiSource,
    CustomEmojiValidationResult,
    InvalidCustomEmoji,
    extract_custom_emojis,
    format_invalid_custom_emojis_html,
    format_invalid_custom_emojis_plain,
    merge_invalid_custom_emojis,
    strip_invalid_custom_emojis,
    validate_custom_emojis,
)

logger = logging.getLogger(__name__)

DEFAULT_PARTNER_TEMPLATE = "{emoji}{username}\nID {id} с {date} {text}"
EDIT_POST_TIMEOUT = 25
TELEGRAM_TEXT_LIMIT = 4096
# Активный userbot Premium: Telegram разрешает caption до 2048 символов.
TELEGRAM_PREMIUM_CAPTION_LIMIT = 2048
MAX_FLOODWAIT_RETRIES = 3

_client: Client | None = None
_client_start_lock = asyncio.Lock()
_post_updates_lock = asyncio.Lock()
_post_update_alerted_at: dict[tuple[tuple[tuple[str, int], ...], str], float] = {}
_invalid_emoji_alerted_at: dict[tuple[tuple[tuple[str, int], ...], tuple[int, ...]], float] = {}
POST_UPDATE_ALERT_COOLDOWN = 600
INVALID_EMOJI_ALERT_COOLDOWN = 3600


class PostLengthLimitError(ValueError):
    """Текст поста превышает допустимую длину Telegram."""


class ContinuationMismatchError(ValueError):
    """У постов-продолжений различается набор привязанных пакетов."""


@dataclass
class PostUpdateResult:
    channel_id: str
    message_id: int
    ok: bool
    reason: str
    invalid_custom_emojis: tuple[InvalidCustomEmoji, ...] = ()
    error_kind: str | None = None


@dataclass(frozen=True)
class RenderedPost:
    text: str
    custom_emojis: tuple[CustomEmojiRef, ...] = ()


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


async def _send_editor_alert(alert_text: str) -> None:
    """Отправляет служебную тревогу в лог-чат (с fallback суперадминам)."""
    try:
        from aiogram import Bot
        from bot.utils import notify_log_chat
        from config import BOT_TOKEN, SUPER_ADMIN_IDS

        if not BOT_TOKEN:
            logger.error("Не отправили тревогу об обновлении поста: BOT_TOKEN не задан")
            return
        bot = Bot(BOT_TOKEN)
        try:
            delivered = await notify_log_chat(bot, alert_text)
            if not delivered:
                for admin_id in SUPER_ADMIN_IDS:
                    await bot.send_message(admin_id, alert_text, parse_mode="HTML")
        finally:
            await bot.session.close()
    except Exception:
        logger.exception("Не удалось отправить тревогу об обновлении поста")


def _failure_guidance(error_kind: str | None) -> str:
    if error_kind == "length_limit":
        return (
            "Список в Telegram не менялся: ни один партнёр не был сокращён. "
            "Нужно привязать пост-продолжение либо заменить медиа-пост текстовым."
        )
    if error_kind == "continuation_mismatch":
        return (
            "Список в Telegram не менялся. Проверьте привязку постов-продолжений: "
            "у всех частей должен быть одинаковый набор пакетов."
        )
    if error_kind == "document_invalid":
        return (
            "Список в Telegram не менялся. Telegram отклонил документ/custom emoji "
            "при редактировании — проверьте недоступные эмодзи в шаблоне или у партнёров."
        )
    return "Список в Telegram не менялся. Проверьте причину ошибки выше."


async def _notify_post_update_failure(
    package: Package,
    channel_posts: list[ChannelPost],
    reason: str,
    *,
    error_kind: str | None = None,
    invalid_custom_emojis: tuple[InvalidCustomEmoji, ...] = (),
) -> None:
    """Сообщает в лог-чат о реальной проблеме обновления без спама дублями."""
    post_keys = tuple(sorted({(post.channel_id, post.message_id) for post in channel_posts}))
    cooldown_key = (post_keys, error_kind or "generic")
    now = time.monotonic()
    if now - _post_update_alerted_at.get(cooldown_key, 0) < POST_UPDATE_ALERT_COOLDOWN:
        return
    _post_update_alerted_at[cooldown_key] = now

    post_refs = html_lib.escape(
        ", ".join(f"{channel_id}/{message_id}" for channel_id, message_id in post_keys)
    )
    parts = [
        "🚨 <b>Не обновлён список партнёров</b>",
        f"Пакет: <b>{html_lib.escape(package.name)}</b>",
        f"Пост: <code>{post_refs}</code>",
        f"Причина: {html_lib.escape(reason)}",
    ]
    if invalid_custom_emojis:
        parts.append("")
        parts.append("<b>Недоступные custom emoji:</b>")
        parts.append(format_invalid_custom_emojis_html(invalid_custom_emojis))
    parts.append("")
    parts.append(_failure_guidance(error_kind))
    await _send_editor_alert("\n".join(parts))


async def _notify_invalid_custom_emojis(
    package: Package,
    channel_posts: list[ChannelPost],
    invalid_custom_emojis: tuple[InvalidCustomEmoji, ...],
) -> None:
    """Предупреждает в лог-чат, что пост обновлён с заменой недоступных custom emoji."""
    if not invalid_custom_emojis:
        return
    post_keys = tuple(sorted({(post.channel_id, post.message_id) for post in channel_posts}))
    emoji_ids = tuple(sorted({item.document_id for item in invalid_custom_emojis}))
    cooldown_key = (post_keys, emoji_ids)
    now = time.monotonic()
    if now - _invalid_emoji_alerted_at.get(cooldown_key, 0) < INVALID_EMOJI_ALERT_COOLDOWN:
        return
    _invalid_emoji_alerted_at[cooldown_key] = now

    post_refs = html_lib.escape(
        ", ".join(f"{channel_id}/{message_id}" for channel_id, message_id in post_keys)
    )
    alert_text = (
        "⚠️ <b>Пост обновлён, но найдены недоступные custom emoji</b>\n"
        f"Пакет: <b>{html_lib.escape(package.name)}</b>\n"
        f"Пост: <code>{post_refs}</code>\n\n"
        "Недоступные эмодзи временно заменены на обычные, чтобы пост продолжал обновляться:\n"
        f"{format_invalid_custom_emojis_html(invalid_custom_emojis)}\n\n"
        "Замените эти эмодзи в указанном месте в админке бота."
    )
    await _send_editor_alert(alert_text)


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
        async with _client_start_lock:
            if not client.is_connected:
                await client.start()
    return client


async def validate_html_custom_emojis(
    html_text: str,
    source: CustomEmojiSource | None = None,
    *,
    timeout: float = 8.0,
) -> CustomEmojiValidationResult:
    """Проверяет custom emoji в HTML через активного userbot (0 RPC если эмодзи нет)."""
    refs = extract_custom_emojis(html_text, source=source)
    if not refs:
        return CustomEmojiValidationResult(checked=True, invalid=())
    try:
        client = await asyncio.wait_for(_ensure_client(), timeout=timeout)
    except Exception as exc:
        logger.warning("Пропускаем проверку custom emoji: userbot недоступен (%s)", exc)
        return CustomEmojiValidationResult(checked=False, error=str(exc))
    return await validate_custom_emojis(client, refs, timeout=timeout)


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


def _partner_source_label(partner: Partner) -> str:
    raw_username = (partner.username or "").lstrip("@")
    display_name = (getattr(partner, "display_name", None) or "").strip()
    if raw_username and not raw_username.isdigit():
        return f"@{raw_username}"
    if display_name:
        return display_name
    if partner.telegram_id:
        return f"ID {partner.telegram_id}"
    return f"#{getattr(partner, 'id', '?')}"


def _prepare_template_with_sources(
    package: Package,
    for_aiogram: bool,
    location_id: int | None = None,
) -> tuple[str, str, str, str | None, dict[str, CustomEmojiSource]]:
    """Возвращает header, middle, footer, partner_line_template и карту их источников.

    Шаблон/шапка/подвал хранятся на посте (Location). Для реального
    Telegram-поста используется его location_id; первая привязка пакета
    остаётся fallback для предпросмотра без конкретного поста.
    """
    loc_header = ""
    loc_middle = ""
    loc_footer = ""
    loc_partner_template: str | None = None
    loc_id_resolved: int | None = None
    loc_name_resolved: str = ""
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
            loc_id_resolved = getattr(loc, "id", None)
            loc_name_resolved = getattr(loc, "name", "") or f"ID {loc_id_resolved}"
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

    pkg_id = getattr(package, "id", None)
    pkg_name = getattr(package, "name", "") or f"ID {pkg_id}"

    def _resolve_field(loc_val: str, pkg_attr: str, field_name: str, field_label: str) -> tuple[str, CustomEmojiSource | None]:
        if loc_val and loc_val.strip():
            return loc_val.strip(), CustomEmojiSource(
                entity_type="location",
                entity_id=loc_id_resolved,
                entity_label=loc_name_resolved,
                field_name=field_name,
                field_label=field_label,
            )
        pkg_val = getattr(package, pkg_attr, None)
        if isinstance(pkg_val, str) and pkg_val.strip():
            return pkg_val.strip(), CustomEmojiSource(
                entity_type="package",
                entity_id=pkg_id,
                entity_label=pkg_name,
                field_name=field_name,
                field_label=field_label,
            )
        return "", None

    header, header_src = _resolve_field(loc_header, "header_text", "header_text", "Шапка поста")
    middle, middle_src = _resolve_field(loc_middle, "middle_text", "middle_text", "Текст перед новыми")
    footer, footer_src = _resolve_field(loc_footer, "footer_text", "footer_text", "Подвал поста")

    sources: dict[str, CustomEmojiSource] = {}
    if header_src is not None:
        sources["header"] = header_src
    if middle_src is not None:
        sources["middle"] = middle_src
    if footer_src is not None:
        sources["footer"] = footer_src
    if isinstance(loc_partner_template, str) and loc_partner_template:
        sources["partner_template"] = CustomEmojiSource(
            entity_type="location",
            entity_id=loc_id_resolved,
            entity_label=loc_name_resolved,
            field_name="partner_line_template",
            field_label="Формат партнёра",
        )
    else:
        pkg_pt = getattr(package, "partner_line_template", None)
        if isinstance(pkg_pt, str) and pkg_pt:
            sources["partner_template"] = CustomEmojiSource(
                entity_type="package",
                entity_id=pkg_id,
                entity_label=pkg_name,
                field_name="partner_line_template",
                field_label="Формат партнёра",
            )

    if not for_aiogram:
        header = header.replace("<tg-emoji emoji-id=", "<emoji id=").replace("</tg-emoji>", "</emoji>")
        middle = middle.replace("<tg-emoji emoji-id=", "<emoji id=").replace("</tg-emoji>", "</emoji>")
        footer = footer.replace("<tg-emoji emoji-id=", "<emoji id=").replace("</tg-emoji>", "</emoji>")
    return header, middle, footer, loc_partner_template, sources


def _prepare_template_text(package: Package, for_aiogram: bool,
                           location_id: int | None = None) -> tuple[str, str, str, str | None]:
    """Возвращает header, middle, footer и partner_line_template."""
    header, middle, footer, loc_partner_template, _ = _prepare_template_with_sources(
        package, for_aiogram=for_aiogram, location_id=location_id
    )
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


def _partner_custom_emojis(
    partner: Partner,
    partner_template: str,
    template_source: CustomEmojiSource | None,
    package: Package,
    pkg_auto_text: str,
) -> tuple[CustomEmojiRef, ...]:
    refs: list[CustomEmojiRef] = []
    partner_label = _partner_source_label(partner)
    partner_id = getattr(partner, "id", None)
    raw_username = (partner.username or "").lstrip("@")
    display_name = (getattr(partner, "display_name", None) or "").strip()
    has_username = bool(raw_username or display_name)
    if pkg_auto_text and has_username:
        refs.extend(extract_custom_emojis(
            pkg_auto_text,
            source=CustomEmojiSource(
                entity_type="package",
                entity_id=getattr(package, "id", None),
                entity_label=getattr(package, "name", "") or f"ID {getattr(package, 'id', '?')}",
                field_name="auto_text",
                field_label="Авто-текст пакета",
            ),
        ))
    premium_emoji = (getattr(partner, "premium_emoji", None) or "").strip()
    if premium_emoji:
        refs.extend(extract_custom_emojis(
            premium_emoji,
            source=CustomEmojiSource(
                entity_type="partner",
                entity_id=partner_id,
                entity_label=partner_label,
                field_name="premium_emoji",
                field_label="Premium emoji",
            ),
        ))
    custom_text = (getattr(partner, "custom_text", None) or "").strip()
    if custom_text:
        refs.extend(extract_custom_emojis(
            custom_text,
            source=CustomEmojiSource(
                entity_type="partner",
                entity_id=partner_id,
                entity_label=partner_label,
                field_name="custom_text",
                field_label="Доп. текст партнёра",
            ),
        ))
    if partner_template and template_source is not None:
        refs.extend(extract_custom_emojis(partner_template, source=template_source))
    return tuple(refs)


def _combined_post_parts_with_refs(
    post_packages: list[Package],
    location_id: int | None = None,
):
    if not post_packages:
        return "", (), "", (), "", (), [], []

    header = ""
    header_refs: tuple[CustomEmojiRef, ...] = ()
    middle = ""
    middle_refs: tuple[CustomEmojiRef, ...] = ()
    footer = ""
    footer_refs: tuple[CustomEmojiRef, ...] = ()
    long_term_rows = []
    new_rows = []
    for package in post_packages:
        pkg_header, pkg_middle, pkg_footer, loc_pt, sources = _prepare_template_with_sources(
            package, for_aiogram=False, location_id=location_id
        )
        if not header and pkg_header:
            header = pkg_header
            header_refs = tuple(extract_custom_emojis(pkg_header, source=sources.get("header")))
        if not footer and pkg_footer:
            footer = pkg_footer
            footer_refs = tuple(extract_custom_emojis(pkg_footer, source=sources.get("footer")))
        if not middle and pkg_middle:
            middle = pkg_middle
            middle_refs = tuple(extract_custom_emojis(pkg_middle, source=sources.get("middle")))

        pt = loc_pt or getattr(package, "partner_line_template", None)
        partner_template = pt if (isinstance(pt, str) and pt) else DEFAULT_PARTNER_TEMPLATE
        template_source = sources.get("partner_template")
        pkg_auto_text = (getattr(package, "auto_text", None) or "").strip()
        active_partners = [
            p for p in package.partners
            if p.is_active and not p.is_hidden and p.is_source_present
        ]
        for p in active_partners:
            line = format_partner_line(p, partner_template, pkg_auto_text)
            refs = _partner_custom_emojis(
                p, partner_template, template_source, package, pkg_auto_text
            )
            row = (p.position, p.id, line, refs)
            if p.is_long_term:
                long_term_rows.append(row)
            else:
                new_rows.append(row)

    long_term_items = [(line, refs) for _, _, line, refs in sorted(long_term_rows, key=lambda r: (r[0], r[1]))]
    new_items = [(line, refs) for _, _, line, refs in sorted(new_rows, key=lambda r: (r[0], r[1]))]
    return header, header_refs, middle, middle_refs, footer, footer_refs, long_term_items, new_items


def _combined_post_parts(post_packages: list[Package], location_id: int | None = None):
    header, _, middle, _, footer, _, long_items, new_items = _combined_post_parts_with_refs(
        post_packages, location_id
    )
    return (
        header,
        middle,
        footer,
        [line for line, _ in long_items],
        [line for line, _ in new_items],
    )


def _compose_combined_post(
    post_packages: list[Package],
    location_id: int | None = None,
    text_limit: int = TELEGRAM_TEXT_LIMIT,
) -> RenderedPost:
    if not post_packages:
        return RenderedPost("Список пуст.", ())
    (
        header, header_refs,
        middle, middle_refs,
        footer, footer_refs,
        long_items, new_items,
    ) = _combined_post_parts_with_refs(post_packages, location_id)
    long_term_lines = [line for line, _ in long_items]
    new_lines = [line for line, _ in new_items]
    text = _custom_emoji_for_pyrogram(
        _compose_post_text(header, long_term_lines, middle, new_lines, footer)
    )
    text_length = _telegram_text_length(text)
    if text_length > text_limit:
        raise PostLengthLimitError(
            f"Общий пост '{post_packages[0].name}' требует {text_length} символов, лимит {text_limit}"
        )
    refs: list[CustomEmojiRef] = []
    if header:
        refs.extend(header_refs)
    for _, item_refs in long_items:
        refs.extend(item_refs)
    if new_items:
        if middle:
            refs.extend(middle_refs)
        for _, item_refs in new_items:
            refs.extend(item_refs)
    if footer:
        refs.extend(footer_refs)
    return RenderedPost(text=text, custom_emojis=tuple(refs))


def _compose_combined_post_text(post_packages: list[Package],
                                location_id: int | None = None,
                                text_limit: int = TELEGRAM_TEXT_LIMIT) -> str:
    return _compose_combined_post(
        post_packages, location_id=location_id, text_limit=text_limit
    ).text


def _split_combined_post(
    post_packages: list[Package],
    location_id: int | None,
    text_limits: list[int],
) -> list[RenderedPost]:
    """Делит общий список между постами без потери партнёров и без повторов шапки/подвала."""
    if not post_packages:
        return [RenderedPost("Список пуст.", ()) for _ in text_limits]
    (
        header, header_refs,
        middle, middle_refs,
        footer, footer_refs,
        long_items, new_items,
    ) = _combined_post_parts_with_refs(post_packages, location_id)
    partner_items: list[tuple[bool, str, tuple[CustomEmojiRef, ...]]] = (
        [(True, line, refs) for line, refs in long_items]
        + [(False, line, refs) for line, refs in new_items]
    )

    def try_split(used_count: int) -> list[RenderedPost] | None:
        chunks: list[list[tuple[bool, str, tuple[CustomEmojiRef, ...]]]] = [
            [] for _ in range(used_count)
        ]
        part = 0

        def render_chunk(
            index: int,
            items: list[tuple[bool, str, tuple[CustomEmojiRef, ...]]],
        ) -> RenderedPost:
            long_chunk = [(line, refs) for is_long, line, refs in items if is_long]
            new_chunk = [(line, refs) for is_long, line, refs in items if not is_long]
            use_header = bool(header) and index == 0
            use_middle = bool(middle) and bool(new_chunk)
            use_footer = bool(footer) and index == used_count - 1
            text = _custom_emoji_for_pyrogram(_compose_post_text(
                header if use_header else "",
                [line for line, _ in long_chunk],
                middle if use_middle else "",
                [line for line, _ in new_chunk],
                footer if use_footer else "",
            ))
            refs: list[CustomEmojiRef] = []
            if use_header:
                refs.extend(header_refs)
            for _, item_refs in long_chunk:
                refs.extend(item_refs)
            if use_middle:
                refs.extend(middle_refs)
            for _, item_refs in new_chunk:
                refs.extend(item_refs)
            if use_footer:
                refs.extend(footer_refs)
            return RenderedPost(text=text, custom_emojis=tuple(refs))

        for item in partner_items:
            while part < used_count:
                candidate = chunks[part] + [item]
                if _telegram_text_length(render_chunk(part, candidate).text) <= text_limits[part]:
                    chunks[part].append(item)
                    break
                part += 1
            if part == used_count:
                return None

        rendered_chunks = [render_chunk(index, chunk) for index, chunk in enumerate(chunks)]
        if any(_telegram_text_length(rendered.text) > limit
               for rendered, limit in zip(rendered_chunks, text_limits)):
            return None
        return rendered_chunks

    for used_count in range(1, len(text_limits) + 1):
        rendered_chunks = try_split(used_count)
        if rendered_chunks is not None:
            unused = [
                RenderedPost("Продолжение списка не требуется.", ())
                for _ in range(len(text_limits) - used_count)
            ]
            return rendered_chunks + unused
    raise PostLengthLimitError("Не хватает привязанных постов для полного списка партнёров")


def _split_combined_post_texts(post_packages: list[Package],
                               location_id: int | None,
                               text_limits: list[int]) -> list[str]:
    return [
        post.text
        for post in _split_combined_post(post_packages, location_id, text_limits)
    ]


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


def _render_channel_posts(channel_posts: list[ChannelPost]) -> list[RenderedPost]:
    """Рендерит связанные посты как единый список с метаданными custom emoji.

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

        rendered: dict[tuple[str, int], RenderedPost] = {}
        for (_, _, location_id), posts in groups.items():
            package_sets = {
                linked_ids[(post.channel_id, post.message_id)] for post in posts
            }
            if len(package_sets) != 1:
                raise ContinuationMismatchError(
                    "У постов-продолжений различаются привязанные пакеты"
                )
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
                rendered_posts = [_compose_combined_post(
                    packages, location_id=location_id, text_limit=limits[0]
                )]
            else:
                rendered_posts = _split_combined_post(packages, location_id, limits)
            rendered.update({(post.channel_id, post.message_id): item
                             for post, item in zip(posts, rendered_posts)})
        return [rendered[(cp.channel_id, cp.message_id)] for cp in channel_posts]
    finally:
        db.close()


def _texts_for_channel_posts(channel_posts: list[ChannelPost]) -> list[str]:
    """Рендерит связанные посты как единый список без потери партнёров."""
    return [post.text for post in _render_channel_posts(channel_posts)]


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


async def _invoke_edit_message(
    client: Client,
    channel_id: str,
    message_id: int,
    text: str,
    has_media: bool = False,
) -> None:
    """Выполняет EditMessage с таймаутом и обработкой FloodWait."""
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

    for attempt in range(MAX_FLOODWAIT_RETRIES + 1):
        try:
            await asyncio.wait_for(do_edit(), timeout=EDIT_POST_TIMEOUT)
            return
        except FloodWait as e:
            if attempt >= MAX_FLOODWAIT_RETRIES:
                raise
            logger.warning(f"FloodWait {e.value}s")
            await asyncio.sleep(e.value)


async def _edit_post_with_client(
    client: Client,
    channel_id: str,
    message_id: int,
    text: str,
    has_media: bool = False,
    custom_emojis: tuple[CustomEmojiRef, ...] = (),
) -> PostUpdateResult:
    """Редактирует пост открытым Pyrogram client. parse_mode=HTML."""
    try:
        await _invoke_edit_message(client, channel_id, message_id, text, has_media)
        logger.info(f"✅ Пост обновлён: {channel_id}/{message_id}")
        return PostUpdateResult(channel_id, message_id, True, "обновлён")

    except MessageNotModified:
        logger.info(f"Пост не изменился: {channel_id}/{message_id}")
        return PostUpdateResult(channel_id, message_id, True, "без изменений")
    except DocumentInvalid as e:
        refs = custom_emojis or tuple(extract_custom_emojis(text))
        if not refs:
            logger.error(f"❌ RPC (DocumentInvalid без custom emoji): {e}")
            return PostUpdateResult(
                channel_id, message_id, False, f"RPC: {e}", error_kind="document_invalid"
            )

        validation = await validate_custom_emojis(client, refs)
        if not validation.checked:
            logger.error(
                "❌ DocumentInvalid на %s/%s, не удалось проверить custom emoji: %s",
                channel_id, message_id, validation.error,
            )
            return PostUpdateResult(
                channel_id, message_id, False,
                f"RPC: {e} (не удалось проверить custom emoji: {validation.error})",
                error_kind="document_invalid",
            )
        if not validation.invalid:
            logger.error(
                "❌ DocumentInvalid на %s/%s, но все custom emoji валидны по MTProto: %s",
                channel_id, message_id, e,
            )
            return PostUpdateResult(
                channel_id, message_id, False, f"RPC: {e}", error_kind="document_invalid"
            )

        invalid_ids = {item.document_id for item in validation.invalid}
        sanitized_text = strip_invalid_custom_emojis(text, invalid_ids)
        summary = format_invalid_custom_emojis_plain(validation.invalid)
        if sanitized_text == text:
            logger.error(
                "❌ DocumentInvalid на %s/%s: битые custom emoji найдены (%s), но текст не изменился",
                channel_id, message_id, summary,
            )
            return PostUpdateResult(
                channel_id, message_id, False,
                f"Недоступные custom emoji: {summary}",
                invalid_custom_emojis=validation.invalid,
                error_kind="document_invalid",
            )

        try:
            await _invoke_edit_message(client, channel_id, message_id, sanitized_text, has_media)
            logger.warning(
                "⚠️ Пост обновлён с заменой недоступных custom emoji на обычные: %s/%s — %s",
                channel_id, message_id, summary,
            )
            return PostUpdateResult(
                channel_id, message_id, True,
                "обновлён (недоступные custom emoji заменены на обычные)",
                invalid_custom_emojis=validation.invalid,
            )
        except MessageNotModified:
            logger.warning(
                "⚠️ Пост без изменений (недоступные custom emoji заменены на обычные): %s/%s — %s",
                channel_id, message_id, summary,
            )
            return PostUpdateResult(
                channel_id, message_id, True,
                "без изменений (недоступные custom emoji заменены на обычные)",
                invalid_custom_emojis=validation.invalid,
            )
        except asyncio.TimeoutError:
            logger.warning(f"⚠️ Таймаут повторного обновления поста: {channel_id}/{message_id}")
            return PostUpdateResult(
                channel_id, message_id, False,
                f"таймаут обновления после замены недоступных custom emoji ({summary})",
                invalid_custom_emojis=validation.invalid,
                error_kind="timeout",
            )
        except RPCError as retry_err:
            logger.error(
                "❌ RPC после замены недоступных custom emoji (%s) на %s/%s: %s",
                summary, channel_id, message_id, retry_err,
            )
            return PostUpdateResult(
                channel_id, message_id, False,
                f"RPC после замены битых custom emoji: {retry_err}",
                invalid_custom_emojis=validation.invalid,
                error_kind="document_invalid",
            )
    except asyncio.TimeoutError:
        logger.warning(f"⚠️ Таймаут обновления поста: {channel_id}/{message_id}")
        return PostUpdateResult(channel_id, message_id, False, "таймаут обновления", error_kind="timeout")
    except ChatWriteForbidden:
        logger.warning(f"⚠️ Нет прав на запись: {channel_id}")
        return PostUpdateResult(channel_id, message_id, False, "нет прав на запись", error_kind="permission")
    except MessageIdInvalid:
        logger.warning(f"⚠️ Неверный message_id={message_id} канал={channel_id}")
        return PostUpdateResult(channel_id, message_id, False, "неверный message_id", error_kind="rpc")
    except PeerIdInvalid:
        logger.warning(f"⚠️ Канал недоступен (не добавлен userbot): {channel_id}")
        return PostUpdateResult(channel_id, message_id, False, "канал недоступен для userbot", error_kind="permission")
    except RPCError as e:
        logger.error(f"❌ RPC: {e}")
        return PostUpdateResult(channel_id, message_id, False, f"RPC: {e}", error_kind="rpc")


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
        rendered_posts = _render_channel_posts(channel_posts)
    except PostLengthLimitError as exc:
        logger.error("Не обновили посты пакета '%s': %s", package.name, exc)
        await _notify_post_update_failure(
            package, channel_posts, str(exc), error_kind="length_limit"
        )
        return [PostUpdateResult(
            cp.channel_id, cp.message_id, False, str(exc), error_kind="length_limit"
        ) for cp in channel_posts]
    except ContinuationMismatchError as exc:
        logger.error("Не обновили посты пакета '%s': %s", package.name, exc)
        await _notify_post_update_failure(
            package, channel_posts, str(exc), error_kind="continuation_mismatch"
        )
        return [PostUpdateResult(
            cp.channel_id, cp.message_id, False, str(exc), error_kind="continuation_mismatch"
        ) for cp in channel_posts]
    except ValueError as exc:
        logger.error("Не обновили посты пакета '%s': %s", package.name, exc)
        await _notify_post_update_failure(package, channel_posts, str(exc))
        return [PostUpdateResult(
            cp.channel_id, cp.message_id, False, str(exc)
        ) for cp in channel_posts]

    results: list[PostUpdateResult] = []
    try:
        client = await _ensure_client()
        for cp, rendered in zip(channel_posts, rendered_posts):
            result = await _edit_post_with_client(
                client,
                cp.channel_id,
                cp.message_id,
                rendered.text,
                has_media=cp.has_media,
                custom_emojis=rendered.custom_emojis,
            )
            results.append(result)
            await asyncio.sleep(0.2)
    except asyncio.TimeoutError:
        logger.warning(f"⚠️ Таймаут подключения userbot для пакета '{package.name}'")
        processed = {(r.channel_id, r.message_id) for r in results}
        for cp in channel_posts:
            if (cp.channel_id, cp.message_id) not in processed:
                results.append(PostUpdateResult(
                    cp.channel_id, cp.message_id, False,
                    "таймаут подключения userbot", error_kind="timeout",
                ))

    failed = [result for result in results if not result.ok]
    if failed:
        failed_kinds = {result.error_kind for result in failed if result.error_kind}
        error_kind = next(iter(failed_kinds)) if len(failed_kinds) == 1 else "rpc"
        failed_invalid = merge_invalid_custom_emojis(
            item for result in failed for item in result.invalid_custom_emojis
        )
        await _notify_post_update_failure(
            package,
            channel_posts,
            "; ".join(sorted({result.reason for result in failed})),
            error_kind=error_kind,
            invalid_custom_emojis=failed_invalid,
        )

    degraded_pairs = [
        (cp, result)
        for cp, result in zip(channel_posts, results)
        if result.ok and result.invalid_custom_emojis
    ]
    if degraded_pairs:
        degraded_posts = [cp for cp, _ in degraded_pairs]
        degraded_invalid = merge_invalid_custom_emojis(
            item for _, result in degraded_pairs for item in result.invalid_custom_emojis
        )
        await _notify_invalid_custom_emojis(package, degraded_posts, degraded_invalid)

    return results
