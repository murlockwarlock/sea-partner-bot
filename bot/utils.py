"""Утилиты: проверка прав администратора + парсинг ссылок."""

import asyncio
import html
import logging
import re
from typing import Optional

from aiogram.types import Message, CallbackQuery
from aiogram import Bot
from config import SUPER_ADMIN_IDS, PROXY_URL, LOG_CHAT_ID


def get_pyrogram_proxy() -> Optional[dict]:
    """Парсит PROXY_URL в словарь для Pyrogram Client."""
    if not PROXY_URL:
        return None
    try:
        import urllib.parse
        parsed = urllib.parse.urlparse(PROXY_URL)
        if parsed.scheme in ("socks4", "socks5", "http", "https"):
            proxy_dict = {
                "scheme": parsed.scheme,
                "hostname": parsed.hostname,
                "port": parsed.port,
            }
            if parsed.username:
                proxy_dict["username"] = parsed.username
            if parsed.password:
                proxy_dict["password"] = parsed.password
            return proxy_dict
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Failed to parse proxy for Pyrogram: {e}")
    return None


def is_super_admin(user_id: int) -> bool:
    return user_id in SUPER_ADMIN_IDS


def is_admin(user_id: int, db=None) -> bool:
    """
    Проверяет права:
    1. Суперадмин из .env → True
    2. Администратор из БД → True
    """
    if is_super_admin(user_id):
        return True
    if db is not None:
        from database.crud import is_admin_in_db
        return is_admin_in_db(db, user_id)
    return False


def get_admin_info(user) -> tuple[int, Optional[str]]:
    """Возвращает (telegram_id, username) из объекта User."""
    username = f"@{user.username}" if user.username else None
    return user.id, username


async def admin_only(message: Message, db=None) -> bool:
    if not is_admin(message.from_user.id, db):
        await message.answer("⛔ Нет доступа.")
        return False
    return True


async def admin_only_cb(callback: CallbackQuery, db=None) -> bool:
    if not is_admin(callback.from_user.id, db):
        await callback.answer("⛔ Нет доступа.", show_alert=True)
        return False
    return True


# ── Уведомления в лог-чат ────────────────────────────────────

def _get_configured_chat(setting_key: str, fallback=None):
    from database import crud
    from database.models import SessionLocal

    db = SessionLocal()
    try:
        configured = crud.get_setting(db, setting_key)
    finally:
        db.close()

    target = fallback if configured is None else configured
    if isinstance(target, str):
        target = target.strip()
        if target.lstrip("-").isdigit():
            target = int(target)
    return target or None


async def send_with_retries(bot: Bot, chat_id, text: str, retries: int = 5,
                            base_delay: float = 1.0, parse_mode: str = "HTML",
                            **kwargs) -> bool:
    """Отправляет сообщение с ретраями и экспоненциальным бэкоффом."""
    for attempt in range(retries):
        try:
            await bot.send_message(chat_id=chat_id, text=text,
                                   parse_mode=parse_mode, **kwargs)
            return True
        except Exception as e:
            logger = logging.getLogger(__name__)
            if attempt == retries - 1:
                logger.error(f"Failed to send message to {chat_id} after {retries} retries: {e}")
                return False
            delay = base_delay * (2 ** attempt)
            logger.warning(
                f"Failed to send message to {chat_id} (attempt {attempt + 1}/{retries}): {e}. "
                f"Retrying in {delay}s..."
            )
            await asyncio.sleep(delay)


async def _send_configured_chat(bot: Bot, message: str, setting_key: str,
                                fallback=None, label: str = "configured chat") -> bool:
    target = _get_configured_chat(setting_key, fallback)

    if target:
        return await send_with_retries(bot, target, message, retries=5, base_delay=1.0)
    return False


async def notify_log_chat(bot: Bot, message: str) -> bool:
    """Отправляет действия и ошибки в лог-чат."""
    return await _send_configured_chat(
        bot, message, "log_chat_id", fallback=LOG_CHAT_ID, label="log chat"
    )


async def notify_notification_chat(bot: Bot, message: str) -> bool:
    """Отправляет только уведомления об истекающих сегодня пакетах."""
    return await _send_configured_chat(
        bot, message, "notification_chat_id", label="notification chat"
    )


# ── Парсинг ссылок на посты ───────────────────────────────────

TG_PUBLIC_RE = re.compile(
    r"https?://t\.me/([a-zA-Z][a-zA-Z0-9_]{3,})/(\d+)"
)
TG_PRIVATE_RE = re.compile(
    r"https?://t\.me/c/(\d+)/(\d+)"
)


def parse_post_link(link: str) -> Optional[tuple[str, int]]:
    """
    Парсит ссылку на пост в Telegram.
    Возвращает (channel_id, message_id) или None.

    Поддерживает форматы:
      https://t.me/channel_name/123        → ("@channel_name", 123)
      https://t.me/c/1234567890/123        → ("-1001234567890", 123)
    """
    link = link.strip()

    m = TG_PUBLIC_RE.match(link)
    if m:
        return f"@{m.group(1)}", int(m.group(2))

    m = TG_PRIVATE_RE.match(link)
    if m:
        channel_id = f"-100{m.group(1)}"
        return channel_id, int(m.group(2))

    return None


def make_post_link(channel_id: str, message_id: int) -> Optional[str]:
    """Build a Telegram post URL from a stored channel id and message id."""
    channel = str(channel_id).strip()
    if not channel or not message_id:
        return None
    if channel.startswith("@"):
        return f"https://t.me/{channel[1:]}/{message_id}"
    if channel.startswith("-100") and channel[4:].isdigit():
        return f"https://t.me/c/{channel[4:]}/{message_id}"
    return None


def format_post_ref(channel_id: str, message_id: int) -> str:
    """Human-readable post reference for HTML Telegram messages."""
    label = html.escape(f"{channel_id} / msg {message_id}")
    link = make_post_link(channel_id, message_id)
    if link:
        return f'<a href="{link}">{label}</a>'
    return f"<code>{label}</code>"


def format_package_ref(package, location=None) -> str:
    """Human-readable location/package reference for HTML Telegram messages."""
    pkg_name = html.escape(getattr(package, "name", "") or "—")
    pkg_emoji = html.escape(getattr(package, "emoji", "") or "")
    pkg_id = getattr(package, "source_pg_id", None) or getattr(package, "id", None)
    if location:
        loc_name = html.escape(getattr(location, "name", "") or "—")
        loc_emoji = html.escape(getattr(location, "emoji", "") or "")
        loc_part = f"{loc_emoji} {loc_name}".strip()
    pkg_part = f"{pkg_emoji} {pkg_name}".strip()
    id_part = f" (ID {pkg_id})" if pkg_id is not None else ""
    if location:
        return f"{loc_part} / {pkg_part}{id_part}"
    return f"{pkg_part}{id_part}"


# ── Парсинг username / ссылки на пользователя ────────────────

TG_USER_LINK_RE = re.compile(r"https?://t\.me/([a-zA-Z][a-zA-Z0-9_]{3,})")


def parse_user_link(text: str) -> Optional[str]:
    """
    Из текста вида:
      @username         → "username"
      https://t.me/user → "user"
      123456789         → None (это ID, не username)
    Возвращает чистый username (без @) или None.
    """
    text = text.strip()
    if text.startswith("@"):
        return text.lstrip("@")
    m = TG_USER_LINK_RE.match(text)
    if m:
        return m.group(1)
    return None
