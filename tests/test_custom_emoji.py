"""Тесты валидации custom emoji, provenance и обработки DocumentInvalid."""

import asyncio
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pyrogram import raw
from pyrogram.errors import DocumentInvalid, MessageNotModified, RPCError
from pyrogram.errors.exceptions.bad_request_400 import (
    StickersetInvalid as StickersetInvalid400,
)
from pyrogram.errors.exceptions.not_acceptable_406 import (
    StickersetInvalid as StickersetInvalid406,
)

from database.models import ChannelPost, Location, Package, PackageLocation, Partner
from userbot.custom_emoji import (
    CustomEmojiRef,
    CustomEmojiSource,
    CustomEmojiValidationResult,
    InvalidCustomEmoji,
    InvalidCustomEmojiReason,
    extract_custom_emojis,
    format_invalid_custom_emojis_html,
    strip_invalid_custom_emojis,
    validate_custom_emojis,
)
import userbot.editor as editor_module


def _make_raw_doc(doc_id: int, stickerset=None, *, is_custom_emoji: bool = True, alt: str = "🤩"):
    attrs = []
    if is_custom_emoji:
        attrs.append(raw.types.DocumentAttributeCustomEmoji(
            alt=alt,
            stickerset=stickerset if stickerset is not None else raw.types.InputStickerSetEmpty(),
        ))
    return raw.types.Document(
        id=doc_id,
        access_hash=111,
        file_reference=b"",
        date=0,
        mime_type="video/webm",
        size=100,
        dc_id=2,
        attributes=attrs,
    )


def _make_raw_stickerset_response(set_id: int, doc_ids: list[int]):
    return raw.types.messages.StickerSet(
        set=raw.types.StickerSet(
            id=set_id,
            access_hash=222,
            title="Test Pack",
            short_name="test_pack",
            count=len(doc_ids),
            hash=0,
            emojis=True,
        ),
        packs=[],
        keywords=[],
        documents=[_make_raw_doc(d) for d in doc_ids],
    )


# ── HTML extraction & rewriting ───────────────────────────────

def test_extract_custom_emojis_supports_both_tag_formats_and_sources():
    src = CustomEmojiSource("location", 1, "Паттайя", "middle_text", "Текст перед новыми")
    html = (
        '<b>Шапка</b> <tg-emoji emoji-id="111">💎</tg-emoji> '
        "<emoji id='222'>🤩</emoji> <tg-emoji emoji-id=\"bad\">?</tg-emoji>"
    )

    refs = extract_custom_emojis(html, source=src)

    assert refs == [
        CustomEmojiRef(111, "💎", src),
        CustomEmojiRef(222, "🤩", src),
    ]


def test_strip_invalid_custom_emojis_preserves_valid_tags_and_entities():
    html = (
        '<b>ПАТТАЙЯ &amp; &lt;test&gt;</b>\n'
        '<emoji id="6228778034715957184">😎</emoji>'
        '<emoji id="5334523697174683404">🤩</emoji>'
        '<a href="https://t.me/SEA_Global/35"><b>ССЫЛКА</b></a> '
        '<tg-emoji emoji-id="5334523697174683404">🤩</tg-emoji>'
    )

    result = strip_invalid_custom_emojis(html, {5334523697174683404})

    assert result == (
        '<b>ПАТТАЙЯ &amp; &lt;test&gt;</b>\n'
        '<emoji id="6228778034715957184">😎</emoji>'
        '🤩'
        '<a href="https://t.me/SEA_Global/35"><b>ССЫЛКА</b></a> '
        '🤩'
    )


# ── MTProto validation ────────────────────────────────────────

@pytest.mark.asyncio
async def test_validate_custom_emojis_zero_rpc_when_empty():
    client = MagicMock()
    client.invoke = AsyncMock()

    result = await validate_custom_emojis(client, [])

    assert result == CustomEmojiValidationResult(checked=True, invalid=())
    client.invoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_validate_custom_emojis_classifies_every_protocol_failure_and_deduplicates_sets():
    valid_set = raw.types.InputStickerSetID(id=10, access_hash=100)
    deleted_400_set = raw.types.InputStickerSetID(id=20, access_hash=200)
    deleted_406_set = raw.types.InputStickerSetID(id=30, access_hash=300)
    trimmed_set = raw.types.InputStickerSetID(id=40, access_hash=400)

    docs_response = [
        _make_raw_doc(1, stickerset=valid_set, alt="😎"),
        _make_raw_doc(2, stickerset=valid_set, alt="🙂"),
        raw.types.DocumentEmpty(id=3),
        _make_raw_doc(4, is_custom_emoji=False),
        _make_raw_doc(5, stickerset=raw.types.InputStickerSetEmpty(), alt="🤩"),
        _make_raw_doc(6, stickerset=deleted_400_set, alt="🔥"),
        _make_raw_doc(7, stickerset=deleted_406_set, alt="⚡"),
        _make_raw_doc(8, stickerset=trimmed_set, alt="🌟"),
    ]
    # doc_id=9 is omitted completely (NOT_FOUND)

    stickerset_calls = []

    async def fake_invoke(req):
        if isinstance(req, raw.functions.messages.GetCustomEmojiDocuments):
            return docs_response
        if isinstance(req, raw.functions.messages.GetStickerSet):
            stickerset_calls.append(req.stickerset.id)
            if req.stickerset.id == 10:
                return _make_raw_stickerset_response(10, [1, 2])
            if req.stickerset.id == 20:
                raise StickersetInvalid400()
            if req.stickerset.id == 30:
                raise StickersetInvalid406()
            if req.stickerset.id == 40:
                return _make_raw_stickerset_response(40, [999])
        raise AssertionError(f"Unexpected request: {req}")

    client = MagicMock()
    client.invoke = AsyncMock(side_effect=fake_invoke)

    src_a = CustomEmojiSource("location", 1, "Паттайя", "middle_text", "Текст перед новыми")
    src_b = CustomEmojiSource("partner", 7, "@vasya", "premium_emoji", "Premium emoji")
    refs = [
        CustomEmojiRef(1, "😎"),
        CustomEmojiRef(2, "🙂"),
        CustomEmojiRef(3, "❓"),
        CustomEmojiRef(4, "📄"),
        CustomEmojiRef(5, "🤩", src_a),
        CustomEmojiRef(5, "🤩", src_b),
        CustomEmojiRef(6, "🔥"),
        CustomEmojiRef(7, "⚡"),
        CustomEmojiRef(8, "🌟"),
        CustomEmojiRef(9, "👻"),
    ]

    result = await validate_custom_emojis(client, refs)

    assert result.checked is True
    # Valid set (10) queried only ONCE for both doc 1 and doc 2
    assert stickerset_calls.count(10) == 1
    assert [(i.document_id, i.reason) for i in result.invalid] == [
        (3, InvalidCustomEmojiReason.NOT_FOUND),
        (4, InvalidCustomEmojiReason.NOT_CUSTOM_EMOJI),
        (5, InvalidCustomEmojiReason.STICKERSET_EMPTY),
        (6, InvalidCustomEmojiReason.STICKERSET_DELETED),
        (7, InvalidCustomEmojiReason.STICKERSET_DELETED),
        (8, InvalidCustomEmojiReason.REMOVED_FROM_STICKERSET),
        (9, InvalidCustomEmojiReason.NOT_FOUND),
    ]
    item_5 = next(i for i in result.invalid if i.document_id == 5)
    assert item_5.sources == (src_a, src_b)


@pytest.mark.asyncio
async def test_validate_custom_emojis_returns_unchecked_on_timeout():
    client = MagicMock()
    client.invoke = AsyncMock(side_effect=asyncio.TimeoutError())

    result = await validate_custom_emojis(client, [CustomEmojiRef(123, "🤩")])

    assert result.checked is False
    assert result.invalid == ()


@pytest.mark.asyncio
async def test_validate_custom_emojis_batches_by_200():
    seen_batches = []
    valid_set = raw.types.InputStickerSetID(id=1, access_hash=1)

    async def fake_invoke(req):
        if isinstance(req, raw.functions.messages.GetCustomEmojiDocuments):
            seen_batches.append(len(req.document_id))
            return [_make_raw_doc(d, stickerset=valid_set) for d in req.document_id]
        if isinstance(req, raw.functions.messages.GetStickerSet):
            return _make_raw_stickerset_response(1, list(range(1, 251)))
        raise AssertionError(req)

    client = MagicMock()
    client.invoke = AsyncMock(side_effect=fake_invoke)
    refs = [CustomEmojiRef(i, "😀") for i in range(1, 251)]

    result = await validate_custom_emojis(client, refs)

    assert seen_batches == [200, 50]
    assert result.checked is True
    assert result.invalid == ()


# ── Provenance in editor rendering ────────────────────────────

def test_render_channel_posts_tracks_exact_provenance(db, monkeypatch):
    monkeypatch.setattr(editor_module, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)

    loc = Location(
        name="Паттайя недвижимость",
        header_text='<tg-emoji emoji-id="101">😎</tg-emoji> <b>ШАПКА</b>',
        middle_text='<tg-emoji emoji-id="5334523697174683404">🤩</tg-emoji><b>НОВЫЕ</b>',
        footer_text='<tg-emoji emoji-id="102">🔴</tg-emoji> ПОДВАЛ',
    )
    pkg = Package(name="PRO", auto_text='<tg-emoji emoji-id="103">⭐</tg-emoji>')
    db.add_all([loc, pkg])
    db.flush()
    db.add(PackageLocation(package_id=pkg.id, location_id=loc.id, position=0))
    db.add(Partner(
        package_id=pkg.id,
        username="@newbie",
        telegram_id=555,
        start_date=date.today() - timedelta(days=5),
        end_date=date.today() + timedelta(days=25),
        is_active=True,
        is_long_term=False,
        premium_emoji='<tg-emoji emoji-id="104">💎</tg-emoji>',
        custom_text='<tg-emoji emoji-id="105">🏆</tg-emoji> топ',
    ))
    cp = ChannelPost(
        package_id=pkg.id,
        location_id=loc.id,
        channel_id="@SEA_Global",
        message_id=35,
        has_media=True,
        continuation_group_id="loc:1:channel:@SEA_Global",
        part_order=0,
    )
    db.add(cp)
    db.flush()

    rendered = editor_module._render_channel_posts([cp])

    assert len(rendered) == 1
    by_id = {ref.document_id: ref.source for ref in rendered[0].custom_emojis}
    assert by_id[101].describe() == "Пост «Паттайя недвижимость» → Шапка поста"
    assert by_id[5334523697174683404].describe() == "Пост «Паттайя недвижимость» → Текст перед новыми"
    assert by_id[102].describe() == "Пост «Паттайя недвижимость» → Подвал поста"
    assert by_id[103].describe() == "Пакет «PRO» → Авто-текст пакета"
    assert by_id[104].describe() == "Партнёр @newbie → Premium emoji"
    assert by_id[105].describe() == "Партнёр @newbie → Доп. текст партнёра"


def test_render_channel_posts_omits_middle_refs_when_no_new_partners(db, monkeypatch):
    monkeypatch.setattr(editor_module, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)

    loc = Location(
        name="Паттайя",
        header_text="HEADER",
        middle_text='<tg-emoji emoji-id="5334523697174683404">🤩</tg-emoji><b>НОВЫЕ</b>',
        footer_text="FOOTER",
    )
    pkg = Package(name="PRO")
    db.add_all([loc, pkg])
    db.flush()
    db.add(PackageLocation(package_id=pkg.id, location_id=loc.id, position=0))
    db.add(Partner(
        package_id=pkg.id,
        username="@veteran",
        telegram_id=555,
        start_date=date(2023, 1, 1),
        end_date=date.today() + timedelta(days=25),
        is_active=True,
        is_long_term=True,
    ))
    cp = ChannelPost(
        package_id=pkg.id, location_id=loc.id,
        channel_id="@SEA_Global", message_id=35, has_media=True,
    )
    db.add(cp)
    db.flush()

    rendered = editor_module._render_channel_posts([cp])

    assert rendered[0].custom_emojis == ()


# ── End-to-end DocumentInvalid recovery & alerting ────────────

@pytest.mark.asyncio
async def test_document_invalid_degrades_only_broken_emoji_and_alerts(db, monkeypatch):
    monkeypatch.setattr(editor_module, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    editor_module._invalid_emoji_alerted_at.clear()
    editor_module._post_update_alerted_at.clear()

    loc = Location(
        name="Паттайя недвижимость",
        header_text='<tg-emoji emoji-id="111">😎</tg-emoji> ШАПКА',
        middle_text='<tg-emoji emoji-id="5334523697174683404">🤩</tg-emoji><b>НОВЫЕ</b>',
        footer_text="ПОДВАЛ",
    )
    pkg = Package(name="PRO")
    db.add_all([loc, pkg])
    db.flush()
    db.add(PackageLocation(package_id=pkg.id, location_id=loc.id, position=0))
    db.add(Partner(
        package_id=pkg.id,
        username="@newbie",
        telegram_id=123,
        start_date=date.today() - timedelta(days=2),
        end_date=date.today() + timedelta(days=28),
        is_active=True,
        is_long_term=False,
    ))
    cp = ChannelPost(
        package_id=pkg.id, location_id=loc.id,
        channel_id="@SEA_Global", message_id=35, has_media=True,
    )
    db.add(cp)
    db.flush()

    valid_set = raw.types.InputStickerSetID(id=1, access_hash=1)
    edited_captions = []

    async def fake_edit_caption(chat_id, message_id, caption, parse_mode):
        edited_captions.append(caption)
        if 'id="5334523697174683404"' in caption:
            raise DocumentInvalid()

    async def fake_invoke(req):
        if isinstance(req, raw.functions.messages.GetCustomEmojiDocuments):
            return [
                _make_raw_doc(111, stickerset=valid_set, alt="😎"),
                _make_raw_doc(5334523697174683404, stickerset=raw.types.InputStickerSetEmpty(), alt="🤩"),
            ]
        if isinstance(req, raw.functions.messages.GetStickerSet):
            return _make_raw_stickerset_response(1, [111])
        raise AssertionError(req)

    client = MagicMock()
    client.edit_message_caption = AsyncMock(side_effect=fake_edit_caption)
    client.invoke = AsyncMock(side_effect=fake_invoke)
    monkeypatch.setattr(editor_module, "_ensure_client", AsyncMock(return_value=client))

    alerts = []
    monkeypatch.setattr(editor_module, "_send_editor_alert", AsyncMock(side_effect=alerts.append))

    results = await editor_module.update_package_posts_detailed(pkg, [cp])

    assert len(results) == 1
    assert results[0].ok is True
    assert len(results[0].invalid_custom_emojis) == 1
    broken = results[0].invalid_custom_emojis[0]
    assert broken.document_id == 5334523697174683404
    assert broken.fallback == "🤩"
    assert broken.reason == InvalidCustomEmojiReason.STICKERSET_EMPTY
    assert broken.sources[0].describe() == "Пост «Паттайя недвижимость» → Текст перед новыми"

    # First attempt failed with DocumentInvalid, second attempt stripped ONLY 5334523697174683404
    assert len(edited_captions) == 2
    assert '<emoji id="111">😎</emoji>' in edited_captions[1]
    assert '5334523697174683404' not in edited_captions[1]
    assert '🤩<b>НОВЫЕ</b>' in edited_captions[1]

    # Exactly 1 clear alert sent (no misleading continuation-post advice)
    assert len(alerts) == 1
    assert "5334523697174683404" in alerts[0]
    assert "Пост «Паттайя недвижимость» → Текст перед новыми" in alerts[0]
    assert "пост-продолжение" not in alerts[0]

    # Second identical run hits cooldown — no duplicate alert spam
    await editor_module.update_package_posts_detailed(pkg, [cp])
    assert len(alerts) == 1


@pytest.mark.asyncio
async def test_document_invalid_does_not_guess_when_all_emojis_valid():
    valid_set = raw.types.InputStickerSetID(id=1, access_hash=1)

    async def fake_invoke(req):
        if isinstance(req, raw.functions.messages.GetCustomEmojiDocuments):
            return [_make_raw_doc(111, stickerset=valid_set, alt="😎")]
        if isinstance(req, raw.functions.messages.GetStickerSet):
            return _make_raw_stickerset_response(1, [111])
        raise AssertionError(req)

    client = MagicMock()
    client.edit_message_text = AsyncMock(side_effect=DocumentInvalid())
    client.invoke = AsyncMock(side_effect=fake_invoke)

    res = await editor_module._edit_post_with_client(
        client, "@chan", 10, '<emoji id="111">😎</emoji> текст', has_media=False
    )

    assert res.ok is False
    assert res.error_kind == "document_invalid"
    assert res.invalid_custom_emojis == ()
    # Must NOT retry blindly with stripped valid emoji
    assert client.edit_message_text.await_count == 1


@pytest.mark.asyncio
async def test_failure_alert_shows_continuation_hint_only_for_length_limit(monkeypatch):
    editor_module._post_update_alerted_at.clear()
    alerts = []
    monkeypatch.setattr(editor_module, "_send_editor_alert", AsyncMock(side_effect=alerts.append))

    pkg = SimpleNamespace(name="TestPkg")
    cp = SimpleNamespace(channel_id="@chan", message_id=1)

    await editor_module._notify_post_update_failure(
        pkg, [cp], "RPC error", error_kind="rpc"
    )
    await editor_module._notify_post_update_failure(
        pkg, [cp], "Лимит 2048", error_kind="length_limit"
    )

    assert len(alerts) == 2
    assert "пост-продолжение" not in alerts[0]
    assert "пост-продолжение" in alerts[1]


# ── Write-time validation in handlers ─────────────────────────

@pytest.mark.asyncio
async def test_template_preview_warns_about_invalid_custom_emoji(db, monkeypatch):
    import bot.handlers.admin as admin_mod

    monkeypatch.setattr(admin_mod, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(admin_mod, "admin_only", AsyncMock(return_value=True))

    invalid_res = CustomEmojiValidationResult(
        checked=True,
        invalid=(InvalidCustomEmoji(5334523697174683404, "🤩", InvalidCustomEmojiReason.STICKERSET_DELETED),),
    )
    monkeypatch.setattr(admin_mod, "validate_html_custom_emojis", AsyncMock(return_value=invalid_res))

    loc = Location(name="Паттайя", header_text="H", footer_text="F")
    db.add(loc)
    db.flush()

    state = MagicMock()
    state.update_data = AsyncMock()
    state.get_data = AsyncMock(return_value={"location_id": loc.id, "part": "middle"})
    state.set_state = AsyncMock()

    message = MagicMock()
    message.html_text = '<tg-emoji emoji-id="5334523697174683404">🤩</tg-emoji><b>НОВЫЕ</b>'
    message.text = "🤩НОВЫЕ"
    message.answer = AsyncMock()

    await admin_mod.pkg_edit_template_text(message, state)

    first_call_text = message.answer.await_args_list[0].args[0]
    assert "недоступные custom emoji" in first_call_text
    assert "5334523697174683404" in first_call_text
    assert "стикерпак удалён" in first_call_text


@pytest.mark.asyncio
async def test_partner_emoji_save_rejects_confirmed_invalid_emoji(db, monkeypatch):
    import bot.handlers.partners as partners_mod

    monkeypatch.setattr(partners_mod, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(partners_mod, "admin_only", AsyncMock(return_value=True))

    invalid_res = CustomEmojiValidationResult(
        checked=True,
        invalid=(InvalidCustomEmoji(5334523697174683404, "🤩", InvalidCustomEmojiReason.STICKERSET_DELETED),),
    )
    monkeypatch.setattr(partners_mod, "validate_html_custom_emojis", AsyncMock(return_value=invalid_res))

    pkg = Package(name="PRO")
    db.add(pkg)
    db.flush()
    partner = Partner(
        package_id=pkg.id,
        username="@user",
        telegram_id=1,
        start_date=date(2026, 1, 1),
        end_date=date(2027, 1, 1),
        is_active=True,
    )
    db.add(partner)
    db.flush()

    state = MagicMock()
    state.get_data = AsyncMock(return_value={"partner_id": partner.id, "package_id": pkg.id})

    message = MagicMock()
    message.html_text = '<tg-emoji emoji-id="5334523697174683404">🤩</tg-emoji>'
    message.from_user = SimpleNamespace(id=1, username="admin")
    message.answer = AsyncMock()

    await partners_mod.partner_appearance_emoji_save(message, state)

    assert partner.premium_emoji == ""
    reply = message.answer.await_args.args[0]
    assert "Недоступный custom emoji" in reply
    assert "5334523697174683404" in reply


@pytest.mark.asyncio
async def test_partner_text_save_sends_separate_warning_before_menu_edit(db, monkeypatch):
    import bot.handlers.partners as partners_mod

    monkeypatch.setattr(partners_mod, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(partners_mod, "admin_only", AsyncMock(return_value=True))
    monkeypatch.setattr(partners_mod, "_update_appearance_posts", AsyncMock())
    monkeypatch.setattr(partners_mod, "_show_appearance_menu", AsyncMock())

    invalid_res = CustomEmojiValidationResult(
        checked=True,
        invalid=(InvalidCustomEmoji(5334523697174683404, "🤩", InvalidCustomEmojiReason.STICKERSET_DELETED),),
    )
    monkeypatch.setattr(partners_mod, "validate_html_custom_emojis", AsyncMock(return_value=invalid_res))

    pkg = Package(name="PRO")
    db.add(pkg)
    db.flush()
    partner = Partner(
        package_id=pkg.id,
        username="@user",
        telegram_id=1,
        start_date=date(2026, 1, 1),
        end_date=date(2027, 1, 1),
        is_active=True,
    )
    db.add(partner)
    db.flush()

    state = MagicMock()
    state.get_data = AsyncMock(return_value={"partner_id": partner.id, "package_id": pkg.id})

    message = MagicMock()
    message.html_text = '<tg-emoji emoji-id="5334523697174683404">🤩</tg-emoji> супер'
    message.from_user = SimpleNamespace(id=1, username="admin")
    message.answer = AsyncMock(side_effect=[MagicMock(), MagicMock()])

    await partners_mod.partner_appearance_text_save(message, state)

    assert message.answer.await_count == 2
    warning_text = message.answer.await_args_list[0].args[0]
    assert "5334523697174683404" in warning_text
    assert "недоступные custom emoji" in warning_text


@pytest.mark.asyncio
async def test_refresh_all_posts_reports_degraded_custom_emojis(db, monkeypatch):
    import bot.handlers.admin as admin_mod

    monkeypatch.setattr(admin_mod, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(admin_mod, "admin_only_cb", AsyncMock(return_value=True))

    pkg = Package(name="PRO", source_pg_id=8)
    db.add(pkg)
    db.flush()
    cp = ChannelPost(package_id=pkg.id, channel_id="@SEA_Global", message_id=35, has_media=True)
    db.add(cp)
    db.flush()

    src = CustomEmojiSource("location", 1, "Паттайя недвижимость", "middle_text", "Текст перед новыми")
    degraded_result = editor_module.PostUpdateResult(
        channel_id="@SEA_Global",
        message_id=35,
        ok=True,
        reason="обновлён (недоступные custom emoji заменены на обычные)",
        invalid_custom_emojis=(
            InvalidCustomEmoji(5334523697174683404, "🤩", InvalidCustomEmojiReason.STICKERSET_DELETED, (src,)),
        ),
    )
    monkeypatch.setattr(
        admin_mod, "update_package_posts_detailed", AsyncMock(return_value=[degraded_result])
    )

    callback = MagicMock()
    callback.answer = AsyncMock()
    callback.message = MagicMock()
    callback.message.edit_text = AsyncMock()

    await admin_mod.refresh_all_posts(callback)

    final_text = callback.message.edit_text.await_args_list[-1].args[0]
    assert "Успешно: 1 из 1 пост(ов)." in final_text
    assert "Недоступные custom emoji" in final_text
    assert "5334523697174683404" in final_text
    assert "Пост «Паттайя недвижимость» → Текст перед новыми" in final_text


def test_split_combined_post_assigns_emoji_provenance_per_chunk(db, monkeypatch):
    monkeypatch.setattr(editor_module, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)

    loc = Location(
        name="SplitLoc",
        header_text='<tg-emoji emoji-id="201">😎</tg-emoji> HEADER',
        middle_text='<tg-emoji emoji-id="202">🤩</tg-emoji> NEW',
        footer_text='<tg-emoji emoji-id="203">🔴</tg-emoji> FOOTER',
    )
    pkg = Package(name="SplitPkg")
    db.add_all([loc, pkg])
    db.flush()
    db.add(PackageLocation(package_id=pkg.id, location_id=loc.id, position=0))
    for idx in range(6):
        db.add(Partner(
            package_id=pkg.id,
            username=f"@long_{idx}_{'a' * 20}",
            telegram_id=100 + idx,
            start_date=date(2023, 1, 1),
            end_date=date.today() + timedelta(days=30),
            is_active=True,
            is_long_term=True,
            position=idx,
            premium_emoji='<tg-emoji emoji-id="204">💎</tg-emoji>' if idx == 0 else "",
        ))
    db.add(Partner(
        package_id=pkg.id,
        username="@brand_new",
        telegram_id=999,
        start_date=date.today() - timedelta(days=1),
        end_date=date.today() + timedelta(days=29),
        is_active=True,
        is_long_term=False,
        position=0,
        premium_emoji='<tg-emoji emoji-id="205">✨</tg-emoji>',
    ))
    db.flush()
    db.refresh(pkg)

    parts = editor_module._split_combined_post([pkg], loc.id, [260, 1000, 1000])

    assert len(parts) == 3
    ids_part0 = {r.document_id for r in parts[0].custom_emojis}
    ids_part1 = {r.document_id for r in parts[1].custom_emojis}
    ids_part2 = {r.document_id for r in parts[2].custom_emojis}
    assert 201 in ids_part0 and 204 in ids_part0 and 203 not in ids_part0
    assert 202 in ids_part1 and 205 in ids_part1 and 203 in ids_part1 and 201 not in ids_part1
    assert parts[2].text == "Продолжение списка не требуется."
    assert ids_part2 == set()


@pytest.mark.asyncio
async def test_document_invalid_retry_message_not_modified_and_retry_rpc_failure(monkeypatch):
    invalid_doc = _make_raw_doc(5334523697174683404, stickerset=raw.types.InputStickerSetEmpty(), alt="🤩")

    async def fake_invoke(req):
        if isinstance(req, raw.functions.messages.GetCustomEmojiDocuments):
            return [invalid_doc]
        raise AssertionError(req)

    # Case 1: retry raises MessageNotModified -> ok=True + invalid_custom_emojis preserved
    client1 = MagicMock()
    client1.edit_message_text = AsyncMock(side_effect=[DocumentInvalid(), MessageNotModified()])
    client1.invoke = AsyncMock(side_effect=fake_invoke)
    src = CustomEmojiSource("location", 1, "Паттайя", "middle_text", "Текст перед новыми")
    refs = (CustomEmojiRef(5334523697174683404, "🤩", src),)

    res1 = await editor_module._edit_post_with_client(
        client1, "@chan", 1, '<emoji id="5334523697174683404">🤩</emoji> text',
        has_media=False, custom_emojis=refs,
    )
    assert res1.ok is True
    assert len(res1.invalid_custom_emojis) == 1
    assert res1.invalid_custom_emojis[0].sources == (src,)

    # Case 2: retry raises RPCError -> ok=False + error_kind="document_invalid" + invalid_custom_emojis preserved
    client2 = MagicMock()
    client2.edit_message_text = AsyncMock(side_effect=[DocumentInvalid(), RPCError()])
    client2.invoke = AsyncMock(side_effect=fake_invoke)

    res2 = await editor_module._edit_post_with_client(
        client2, "@chan", 1, '<emoji id="5334523697174683404">🤩</emoji> text',
        has_media=False, custom_emojis=refs,
    )
    assert res2.ok is False
    assert res2.error_kind == "document_invalid"
    assert len(res2.invalid_custom_emojis) == 1


@pytest.mark.asyncio
async def test_validate_html_custom_emojis_skips_client_when_no_custom_emojis(monkeypatch):
    ensure_mock = AsyncMock()
    monkeypatch.setattr(editor_module, "_ensure_client", ensure_mock)

    res = await editor_module.validate_html_custom_emojis("<b>Обычный текст 🤩</b>")

    assert res == CustomEmojiValidationResult(checked=True, invalid=())
    ensure_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_partner_emoji_save_allows_save_when_userbot_unavailable(db, monkeypatch):
    import bot.handlers.partners as partners_mod

    monkeypatch.setattr(partners_mod, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(partners_mod, "admin_only", AsyncMock(return_value=True))
    monkeypatch.setattr(partners_mod, "_update_appearance_posts", AsyncMock())
    monkeypatch.setattr(partners_mod, "_show_appearance_menu", AsyncMock())
    monkeypatch.setattr(
        partners_mod,
        "validate_html_custom_emojis",
        AsyncMock(return_value=CustomEmojiValidationResult(checked=False, error="offline")),
    )

    pkg = Package(name="PRO")
    db.add(pkg)
    db.flush()
    partner = Partner(
        package_id=pkg.id,
        username="@user",
        telegram_id=1,
        start_date=date(2026, 1, 1),
        end_date=date(2027, 1, 1),
        is_active=True,
    )
    db.add(partner)
    db.flush()

    state = MagicMock()
    state.get_data = AsyncMock(return_value={"partner_id": partner.id, "package_id": pkg.id})

    message = MagicMock()
    message.html_text = '<tg-emoji emoji-id="123">💎</tg-emoji>'
    message.from_user = SimpleNamespace(id=1, username="admin")
    message.answer = AsyncMock(return_value=MagicMock())

    await partners_mod.partner_appearance_emoji_save(message, state)

    assert partner.premium_emoji == '<tg-emoji emoji-id="123">💎</tg-emoji>'


@pytest.mark.asyncio
async def test_scheduler_notify_auto_post_update_includes_degraded_emojis(monkeypatch):
    import scheduler.tasks as tasks_mod

    sent = []
    monkeypatch.setattr("bot.utils.notify_log_chat", AsyncMock(side_effect=lambda bot, msg: sent.append(msg)))

    pkg = SimpleNamespace(name="PRO", emoji="🏠", source_pg_id=8, id=1)
    src = CustomEmojiSource("location", 1, "Паттайя", "middle_text", "Текст перед новыми")
    result = editor_module.PostUpdateResult(
        channel_id="@SEA_Global",
        message_id=35,
        ok=True,
        reason="обновлён (недоступные custom emoji заменены на обычные)",
        invalid_custom_emojis=(
            InvalidCustomEmoji(5334523697174683404, "🤩", InvalidCustomEmojiReason.STICKERSET_DELETED, (src,)),
        ),
    )

    await tasks_mod._notify_auto_post_update(MagicMock(), pkg, [result], "синхронизация PostgreSQL")

    assert len(sent) == 1
    assert "5334523697174683404" in sent[0]
    assert "Пост «Паттайя» → Текст перед новыми" in sent[0]

