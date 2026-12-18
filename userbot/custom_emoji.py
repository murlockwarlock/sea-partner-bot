"""
Валидация, извлечение и безопасная деградация Telegram custom emoji.

Работает строго по контракту Telegram MTProto без эвристик:
- Парсинг и переписывание HTML через html.parser.HTMLParser (поддерживает
  форматы aiogram `<tg-emoji emoji-id="...">` и Pyrogram `<emoji id="...">`).
- Проверка доступности document_id через raw MTProto:
  `messages.GetCustomEmojiDocuments` + `messages.GetStickerSet`.
- Отслеживание точного источника каждого custom emoji (локация/пакет/партнёр и поле).
"""

from __future__ import annotations

import asyncio
import html as html_lib
import logging
from dataclasses import dataclass
from enum import Enum
from html.parser import HTMLParser
from typing import Iterable, Sequence

from pyrogram import raw
from pyrogram.errors import RPCError
from pyrogram.errors.exceptions.bad_request_400 import (
    StickersetInvalid as StickersetInvalid400,
)
from pyrogram.errors.exceptions.not_acceptable_406 import (
    StickersetInvalid as StickersetInvalid406,
)

logger = logging.getLogger(__name__)

STICKERSET_INVALID_ERRORS = (StickersetInvalid400, StickersetInvalid406)
MAX_CUSTOM_EMOJI_BATCH = 200
CUSTOM_EMOJI_VALIDATE_TIMEOUT = 10.0

CUSTOM_EMOJI_TAG_ATTRS = {
    "tg-emoji": "emoji-id",
    "emoji": "id",
}


class InvalidCustomEmojiReason(str, Enum):
    NOT_FOUND = "not_found"
    NOT_CUSTOM_EMOJI = "not_custom_emoji"
    STICKERSET_EMPTY = "stickerset_empty"
    STICKERSET_DELETED = "stickerset_deleted"
    REMOVED_FROM_STICKERSET = "removed_from_stickerset"

    @property
    def label(self) -> str:
        return {
            InvalidCustomEmojiReason.NOT_FOUND: "документ не найден в Telegram",
            InvalidCustomEmojiReason.NOT_CUSTOM_EMOJI: "документ не является custom emoji",
            InvalidCustomEmojiReason.STICKERSET_EMPTY: "эмодзи не привязан к стикерпаку",
            InvalidCustomEmojiReason.STICKERSET_DELETED: "стикерпак удалён",
            InvalidCustomEmojiReason.REMOVED_FROM_STICKERSET: "эмодзи удалён из стикерпака",
        }[self]


@dataclass(frozen=True)
class CustomEmojiSource:
    """Точный источник custom emoji в базе данных бота."""

    entity_type: str   # "location" | "package" | "partner"
    entity_id: int | None
    entity_label: str
    field_name: str
    field_label: str

    def describe(self) -> str:
        if self.entity_type == "location":
            return f"Пост «{self.entity_label}» → {self.field_label}"
        if self.entity_type == "package":
            return f"Пакет «{self.entity_label}» → {self.field_label}"
        if self.entity_type == "partner":
            return f"Партнёр {self.entity_label} → {self.field_label}"
        return f"{self.entity_label} → {self.field_label}"


@dataclass(frozen=True)
class CustomEmojiRef:
    """Ссылка на custom emoji в HTML-фрагменте с его fallback-символом и источником."""

    document_id: int
    fallback: str
    source: CustomEmojiSource | None = None


@dataclass(frozen=True)
class InvalidCustomEmoji:
    """Подтверждённо недоступный custom emoji по ответу Telegram MTProto."""

    document_id: int
    fallback: str
    reason: InvalidCustomEmojiReason
    sources: tuple[CustomEmojiSource, ...] = ()


@dataclass(frozen=True)
class CustomEmojiValidationResult:
    """Результат проверки списка custom emoji через MTProto."""

    checked: bool
    invalid: tuple[InvalidCustomEmoji, ...] = ()
    error: str | None = None


def _parse_custom_emoji_id(tag: str, attrs: list[tuple[str, str | None]]) -> int | None:
    expected_attr = CUSTOM_EMOJI_TAG_ATTRS.get(tag.lower())
    if not expected_attr:
        return None
    for attr_name, attr_val in attrs:
        if attr_name.lower() == expected_attr and attr_val is not None:
            raw_val = attr_val.strip()
            try:
                return int(raw_val)
            except ValueError:
                return None
    return None


class _CustomEmojiExtractor(HTMLParser):
    def __init__(self, source: CustomEmojiSource | None):
        super().__init__(convert_charrefs=True)
        self._source = source
        self._stack: list[tuple[str, int, list[str]]] = []
        self.refs: list[CustomEmojiRef] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        doc_id = _parse_custom_emoji_id(tag_lower, attrs)
        if doc_id is not None:
            self._stack.append((tag_lower, doc_id, []))

    def handle_data(self, data: str) -> None:
        if self._stack:
            self._stack[-1][2].append(data)

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if not self._stack:
            return
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == tag_lower:
                _, doc_id, parts = self._stack.pop(idx)
                fallback = "".join(parts)
                self.refs.append(CustomEmojiRef(
                    document_id=doc_id,
                    fallback=fallback,
                    source=self._source,
                ))
                break

    def finalize(self) -> None:
        while self._stack:
            _, doc_id, parts = self._stack.pop(0)
            self.refs.append(CustomEmojiRef(
                document_id=doc_id,
                fallback="".join(parts),
                source=self._source,
            ))


def extract_custom_emojis(
    html_text: str,
    source: CustomEmojiSource | None = None,
) -> list[CustomEmojiRef]:
    """Извлекает все custom emoji из HTML-строки с сохранением порядка."""
    if not html_text:
        return []
    lowered = html_text.lower()
    if "tg-emoji" not in lowered and "<emoji" not in lowered:
        return []
    parser = _CustomEmojiExtractor(source=source)
    parser.feed(html_text)
    parser.close()
    parser.finalize()
    return parser.refs


class _CustomEmojiStripper(HTMLParser):
    """Удаляет только теги <tg-emoji>/<emoji> из invalid_ids, оставляя fallback-текст."""

    def __init__(self, invalid_ids: frozenset[int]):
        super().__init__(convert_charrefs=False)
        self._invalid_ids = invalid_ids
        self._stack: list[tuple[str, bool]] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in CUSTOM_EMOJI_TAG_ATTRS:
            doc_id = _parse_custom_emoji_id(tag_lower, attrs)
            should_strip = doc_id is not None and doc_id in self._invalid_ids
            self._stack.append((tag_lower, should_strip))
            if not should_strip:
                self.parts.append(self.get_starttag_text() or f"<{tag}>")
            return
        self.parts.append(self.get_starttag_text() or f"<{tag}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in CUSTOM_EMOJI_TAG_ATTRS:
            doc_id = _parse_custom_emoji_id(tag_lower, attrs)
            if doc_id is not None and doc_id in self._invalid_ids:
                return
        self.parts.append(self.get_starttag_text() or f"<{tag}/>")

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower in CUSTOM_EMOJI_TAG_ATTRS and self._stack:
            for idx in range(len(self._stack) - 1, -1, -1):
                if self._stack[idx][0] == tag_lower:
                    _, should_strip = self._stack.pop(idx)
                    if not should_strip:
                        self.parts.append(f"</{tag}>")
                    return
        self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_entityref(self, name: str) -> None:
        self.parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.parts.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        self.parts.append(f"<!--{data}-->")


def strip_invalid_custom_emojis(html_text: str, invalid_ids: Iterable[int]) -> str:
    """Заменяет в HTML только указанные custom emoji на их обычный fallback-символ."""
    invalid_set = frozenset(invalid_ids)
    if not html_text or not invalid_set:
        return html_text
    lowered = html_text.lower()
    if "tg-emoji" not in lowered and "<emoji" not in lowered:
        return html_text
    parser = _CustomEmojiStripper(invalid_set)
    parser.feed(html_text)
    parser.close()
    return "".join(parser.parts)


def _stickerset_cache_key(stickerset: raw.base.InputStickerSet) -> tuple:
    if isinstance(stickerset, raw.types.InputStickerSetID):
        return ("id", stickerset.id, stickerset.access_hash)
    if isinstance(stickerset, raw.types.InputStickerSetShortName):
        return ("short_name", stickerset.short_name)
    return ("type", type(stickerset).__name__)


def merge_invalid_custom_emojis(
    items: Iterable[InvalidCustomEmoji],
) -> tuple[InvalidCustomEmoji, ...]:
    """Объединяет дубли по document_id с сохранением порядка и всех источников."""
    by_id: dict[int, tuple[str, InvalidCustomEmojiReason, list[CustomEmojiSource]]] = {}
    for item in items:
        existing = by_id.get(item.document_id)
        if existing is None:
            by_id[item.document_id] = (item.fallback, item.reason, list(item.sources))
        else:
            fallback, reason, sources = existing
            if not fallback and item.fallback:
                fallback = item.fallback
            for src in item.sources:
                if src not in sources:
                    sources.append(src)
            by_id[item.document_id] = (fallback, reason, sources)
    return tuple(
        InvalidCustomEmoji(
            document_id=doc_id,
            fallback=fallback,
            reason=reason,
            sources=tuple(sources),
        )
        for doc_id, (fallback, reason, sources) in by_id.items()
    )


async def validate_custom_emojis(
    client,
    refs: Sequence[CustomEmojiRef],
    *,
    timeout: float = CUSTOM_EMOJI_VALIDATE_TIMEOUT,
) -> CustomEmojiValidationResult:
    """Проверяет custom emoji через MTProto (GetCustomEmojiDocuments + GetStickerSet).

    При сетевой ошибке / таймауте возвращает `checked=False` и не помечает
    валидные эмодзи как сломанные.
    """
    aggregated: dict[int, tuple[str, list[CustomEmojiSource]]] = {}
    for ref in refs:
        entry = aggregated.get(ref.document_id)
        if entry is None:
            sources = [ref.source] if ref.source is not None else []
            aggregated[ref.document_id] = (ref.fallback, sources)
        else:
            fallback, sources = entry
            if not fallback and ref.fallback:
                fallback = ref.fallback
            if ref.source is not None and ref.source not in sources:
                sources.append(ref.source)
            aggregated[ref.document_id] = (fallback, sources)

    if not aggregated:
        return CustomEmojiValidationResult(checked=True, invalid=())

    ordered_ids = list(aggregated.keys())
    docs_by_id: dict[int, raw.types.Document] = {}

    try:
        for offset in range(0, len(ordered_ids), MAX_CUSTOM_EMOJI_BATCH):
            batch = ordered_ids[offset:offset + MAX_CUSTOM_EMOJI_BATCH]
            docs = await asyncio.wait_for(
                client.invoke(
                    raw.functions.messages.GetCustomEmojiDocuments(document_id=batch)
                ),
                timeout=timeout,
            )
            for doc in docs:
                if isinstance(doc, raw.types.Document):
                    docs_by_id[doc.id] = doc
    except (RPCError, asyncio.TimeoutError, OSError) as exc:
        logger.warning("Не удалось проверить custom emoji через GetCustomEmojiDocuments: %s", exc)
        return CustomEmojiValidationResult(checked=False, error=str(exc))

    reasons_by_id: dict[int, InvalidCustomEmojiReason] = {}
    sets_to_check: dict[tuple, tuple[raw.base.InputStickerSet, list[int]]] = {}

    for doc_id in ordered_ids:
        doc = docs_by_id.get(doc_id)
        if doc is None:
            reasons_by_id[doc_id] = InvalidCustomEmojiReason.NOT_FOUND
            continue

        custom_attr = next(
            (
                attr for attr in getattr(doc, "attributes", ())
                if isinstance(attr, raw.types.DocumentAttributeCustomEmoji)
            ),
            None,
        )
        if custom_attr is None:
            reasons_by_id[doc_id] = InvalidCustomEmojiReason.NOT_CUSTOM_EMOJI
            continue

        stickerset = getattr(custom_attr, "stickerset", None)
        if stickerset is None or isinstance(stickerset, raw.types.InputStickerSetEmpty):
            reasons_by_id[doc_id] = InvalidCustomEmojiReason.STICKERSET_EMPTY
            continue

        set_key = _stickerset_cache_key(stickerset)
        if set_key not in sets_to_check:
            sets_to_check[set_key] = (stickerset, [doc_id])
        else:
            sets_to_check[set_key][1].append(doc_id)

    for _, (stickerset, doc_ids) in sets_to_check.items():
        try:
            sticker_set = await asyncio.wait_for(
                client.invoke(
                    raw.functions.messages.GetStickerSet(
                        stickerset=stickerset,
                        hash=0,
                    )
                ),
                timeout=timeout,
            )
        except STICKERSET_INVALID_ERRORS:
            for doc_id in doc_ids:
                reasons_by_id[doc_id] = InvalidCustomEmojiReason.STICKERSET_DELETED
            continue
        except (RPCError, asyncio.TimeoutError, OSError) as exc:
            logger.warning("Не удалось проверить стикерпак custom emoji через GetStickerSet: %s", exc)
            return CustomEmojiValidationResult(checked=False, error=str(exc))

        pack_doc_ids = {
            doc.id
            for doc in getattr(sticker_set, "documents", ())
            if isinstance(doc, raw.types.Document)
        }
        for doc_id in doc_ids:
            if doc_id not in pack_doc_ids:
                reasons_by_id[doc_id] = InvalidCustomEmojiReason.REMOVED_FROM_STICKERSET

    invalid = tuple(
        InvalidCustomEmoji(
            document_id=doc_id,
            fallback=aggregated[doc_id][0],
            reason=reasons_by_id[doc_id],
            sources=tuple(aggregated[doc_id][1]),
        )
        for doc_id in ordered_ids
        if doc_id in reasons_by_id
    )
    return CustomEmojiValidationResult(checked=True, invalid=invalid)


def format_invalid_custom_emojis_html(
    invalid: Sequence[InvalidCustomEmoji],
    *,
    include_sources: bool = True,
) -> str:
    """Форматирует список недоступных custom emoji для HTML-сообщений Telegram."""
    lines: list[str] = []
    for item in invalid:
        symbol = html_lib.escape(item.fallback) if item.fallback else "?"
        reason = html_lib.escape(item.reason.label)
        lines.append(f"• {symbol} (<code>{item.document_id}</code>) — {reason}")
        if include_sources and item.sources:
            places = "; ".join(html_lib.escape(src.describe()) for src in item.sources)
            lines.append(f"  Где: {places}")
    return "\n".join(lines)


def format_invalid_custom_emojis_plain(
    invalid: Sequence[InvalidCustomEmoji],
    *,
    include_sources: bool = True,
) -> str:
    """Форматирует список недоступных custom emoji в обычный текст (для логов/reason)."""
    parts: list[str] = []
    for item in invalid:
        symbol = item.fallback or "?"
        chunk = f"{symbol} (ID {item.document_id} — {item.reason.label})"
        if include_sources and item.sources:
            places = "; ".join(src.describe() for src in item.sources)
            chunk = f"{chunk} [{places}]"
        parts.append(chunk)
    return "; ".join(parts)
