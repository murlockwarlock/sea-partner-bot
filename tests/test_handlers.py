"""Тесты вспомогательных функций хендлеров."""

import pytest
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot.handlers.admin import (
    _active_location_partners,
    _location_partner_order_text,
    _location_partners_list_page,
    _package_panel_kb,
)
from bot.handlers.menu import _chat_status
from bot.handlers.partners import (
    _appearance_candidates, _find_partner_by_id, _find_partners,
    _position_index, parse_date,
)
from bot.utils import (
    format_package_ref, make_post_link, parse_post_link, parse_user_link,
    is_admin, is_super_admin,
)
from database import crud


@pytest.mark.asyncio
async def test_post_bind_is_not_saved_when_userbot_cannot_read_post(
        db, package, monkeypatch):
    import userbot.editor as editor
    from bot.handlers.admin import _complete_post_bind

    state = SimpleNamespace(
        get_data=AsyncMock(return_value={
            "package_id": package.id,
            "channel_id": "@missing",
            "message_id": 99,
        }),
        clear=AsyncMock(),
    )
    monkeypatch.setattr(editor, "get_post_info", AsyncMock(return_value=None))

    result = await _complete_post_bind(
        SimpleNamespace(),
        SimpleNamespace(id=123, username="admin"),
        state,
    )

    assert "Привязка не сохранена" in result
    assert crud.get_channel_posts(db, package.id) == []
    state.clear.assert_awaited_once()


@pytest.mark.asyncio
async def test_post_bind_success_returns_confirmation(db, package, monkeypatch):
    import bot.handlers.admin as admin
    import userbot.editor as editor

    state = SimpleNamespace(
        get_data=AsyncMock(return_value={
            "package_id": package.id,
            "channel_id": "@channel",
            "message_id": 10,
        }),
        clear=AsyncMock(),
    )
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(admin, "SessionLocal", lambda: db)
    monkeypatch.setattr(editor, "get_post_info", AsyncMock(return_value={
        "has_media": True,
    }))
    monkeypatch.setattr(admin, "_auto_sync_if_configured", AsyncMock())
    monkeypatch.setattr(
        admin,
        "update_package_posts_detailed",
        AsyncMock(return_value=[SimpleNamespace(ok=True, reason="обновлён")]),
    )
    monkeypatch.setattr(admin, "notify_log_chat", AsyncMock(return_value=True))

    result = await admin._complete_post_bind(
        SimpleNamespace(),
        SimpleNamespace(id=123, username="admin"),
        state,
    )

    assert result.startswith("✅ Пост привязан (с медиа 🖼)!")
    posts = crud.get_channel_posts(db, package.id)
    assert [(post.channel_id, post.message_id, post.has_media) for post in posts] == [
        ("@channel", 10, True)
    ]


def test_package_panel_back_opens_location_packages():
    keyboard = _package_panel_kb(package_id=59, location_id=7)

    assert keyboard.inline_keyboard[-1][0].callback_data == "card_pkgs:7"


# ── partner positions ─────────────────────────────────────────

def test_position_index_is_one_based():
    assert _position_index("1") == 0
    assert _position_index(" 3 ") == 2


@pytest.mark.parametrize("value", ["0", "-1", "text", ""])
def test_position_index_rejects_invalid_values(value):
    assert _position_index(value) is None


def test_location_partner_lists_start_with_one():
    partner = SimpleNamespace(
        id=10,
        username="@first",
        display_name=None,
        telegram_id=123,
        is_active=True,
        end_date=None,
    )
    rows = [(partner, SimpleNamespace())]
    location = SimpleNamespace(emoji="📍", name="Тест")

    order_text, total = _location_partner_order_text(rows, selected_partner_id=10)
    list_text, total_pages = _location_partners_list_page(location, rows)

    assert order_text.startswith("1.")
    assert total == 1
    assert "\n1. ✅" in list_text
    assert total_pages == 1


def test_active_location_partners_uses_packages_not_location_links(db, location, package):
    from database.models import Partner

    active = Partner(
        package_id=package.id,
        username="@active",
        telegram_id=1,
        start_date=date(2026, 1, 1),
        end_date=date(2027, 1, 1),
        is_active=True,
        position=2,
    )
    inactive = Partner(
        package_id=package.id,
        username="@inactive",
        telegram_id=2,
        start_date=date(2026, 1, 1),
        end_date=date(2027, 1, 1),
        is_active=False,
        position=1,
    )
    db.add_all([active, inactive])
    db.flush()

    assert _active_location_partners(db, location.id) == [active]


def test_find_partner_prefers_telegram_id():
    by_local_id = SimpleNamespace(id=123, telegram_id=999)
    by_telegram_id = SimpleNamespace(id=456, telegram_id=123)
    assert _find_partner_by_id([by_local_id, by_telegram_id], 123) is by_telegram_id


def test_find_partners_supports_username_case_insensitively():
    first = SimpleNamespace(id=1, telegram_id=10, username="@Test_User")
    second = SimpleNamespace(id=2, telegram_id=20, username="@other")

    assert _find_partners([first, second], "@test_user") == [first]
    assert _find_partners([first, second], "TEST_USER") == [first]


def test_appearance_candidates_find_by_telegram_id_and_username(
        db, location, package, active_partner):
    assert _appearance_candidates(db, str(active_partner.telegram_id)) == [active_partner]
    assert _appearance_candidates(db, "@TEST_USER") == [active_partner]
    assert _appearance_candidates(db, "test_user") == [active_partner]


def test_appearance_candidates_respect_location(db, location, package, active_partner):
    from database.models import Location, Package, PackageLocation, Partner

    other_location = Location(name="Другой пост")
    other_package = Package(name="Другой пакет")
    db.add_all([other_location, other_package])
    db.flush()
    db.add(PackageLocation(
        package_id=other_package.id, location_id=other_location.id, position=0
    ))
    duplicate = Partner(
        package_id=other_package.id,
        username=active_partner.username,
        telegram_id=active_partner.telegram_id,
        start_date=date(2025, 1, 1),
        end_date=date(2027, 1, 1),
    )
    db.add(duplicate)
    db.flush()

    assert _appearance_candidates(
        db, str(active_partner.telegram_id), location.id
    ) == [active_partner]


def test_format_package_ref_uses_explicit_location():
    package = SimpleNamespace(name="Пакет", emoji="🏠", source_pg_id=31, id=1)
    location = SimpleNamespace(name="Нячанг", emoji="📍")
    assert format_package_ref(package, location) == "📍 Нячанг / 🏠 Пакет (ID 31)"


def test_format_package_ref_does_not_claim_package_has_no_post():
    package = SimpleNamespace(name="Пакет", emoji="🏠", source_pg_id=31, id=1)
    assert format_package_ref(package) == "🏠 Пакет (ID 31)"


def test_make_post_link_removes_public_channel_at_sign():
    assert make_post_link("@jsjajdfda", 4) == "https://t.me/jsjajdfda/4"


def test_make_post_link_builds_private_channel_link():
    assert make_post_link("-1001234567890", 4) == "https://t.me/c/1234567890/4"


def test_disabled_chat_setting_overrides_config_fallback(db):
    crud.set_setting(db, "log_chat_id", "")
    db.commit()
    assert _chat_status(db, "log_chat_id", -100123) == ("отключён", False)


# ── parse_date ────────────────────────────────────────────────

class TestParseDate:
    def test_valid_date(self):
        d = parse_date("05.2026")
        assert d == date(2026, 5, 1)

    def test_valid_date_with_spaces(self):
        d = parse_date("  01.2025  ")
        assert d == date(2025, 1, 1)

    def test_invalid_month_13(self):
        assert parse_date("13.2025") is None

    def test_invalid_month_00(self):
        assert parse_date("00.2025") is None

    def test_wrong_format_dots(self):
        assert parse_date("2025.05") is None

    def test_wrong_format_slash(self):
        assert parse_date("05/2025") is None

    def test_empty_string(self):
        assert parse_date("") is None

    def test_text(self):
        assert parse_date("январь 2025") is None

    def test_boundary_month_1(self):
        d = parse_date("01.2000")
        assert d == date(2000, 1, 1)

    def test_boundary_month_12(self):
        d = parse_date("12.2099")
        assert d == date(2099, 12, 1)


# ── parse_post_link ───────────────────────────────────────────

class TestParsePostLink:
    def test_public_channel(self):
        result = parse_post_link("https://t.me/mychannel/123")
        assert result == ("@mychannel", 123)

    def test_public_channel_http(self):
        result = parse_post_link("http://t.me/testchan/456")
        assert result == ("@testchan", 456)

    def test_private_channel(self):
        result = parse_post_link("https://t.me/c/1234567890/789")
        assert result == ("-1001234567890", 789)

    def test_with_spaces(self):
        result = parse_post_link("  https://t.me/chan/1  ")
        assert result == ("@chan", 1)

    def test_invalid_link(self):
        assert parse_post_link("https://google.com/123") is None

    def test_plain_text(self):
        assert parse_post_link("not a link at all") is None

    def test_empty(self):
        assert parse_post_link("") is None

    def test_short_username_ignored(self):
        # username должен быть минимум 5 символов (4 буквы после @)
        result = parse_post_link("https://t.me/ab/1")
        assert result is None


# ── parse_user_link ───────────────────────────────────────────

class TestParseUserLink:
    def test_at_username(self):
        assert parse_user_link("@username") == "username"

    def test_tg_link(self):
        assert parse_user_link("https://t.me/username") == "username"

    def test_http_tg_link(self):
        assert parse_user_link("http://t.me/myuser") == "myuser"

    def test_numeric_id_returns_none(self):
        assert parse_user_link("123456789") is None

    def test_empty(self):
        assert parse_user_link("") is None


# ── is_admin / is_super_admin ─────────────────────────────────

class TestIsAdmin:
    def test_super_admin_from_env(self, monkeypatch):
        import bot.utils as utils_mod
        monkeypatch.setattr(utils_mod, "SUPER_ADMIN_IDS", [999])
        assert utils_mod.is_super_admin(999) is True
        assert utils_mod.is_super_admin(1) is False

    def test_is_admin_without_db(self, monkeypatch):
        import bot.utils as utils_mod
        monkeypatch.setattr(utils_mod, "SUPER_ADMIN_IDS", [42])
        assert utils_mod.is_admin(42) is True
        assert utils_mod.is_admin(100) is False

    def test_is_admin_with_db(self, db, admin_user, monkeypatch):
        import bot.utils as utils_mod
        monkeypatch.setattr(utils_mod, "SUPER_ADMIN_IDS", [])
        assert utils_mod.is_admin(admin_user.telegram_id, db) is True
        assert utils_mod.is_admin(999999, db) is False


@pytest.mark.asyncio
async def test_bg_update_move_posts(db, location, package, monkeypatch):
    from bot.handlers.partners import _bg_update_move_posts
    from database.models import ChannelPost
    from unittest.mock import AsyncMock

    cp = ChannelPost(
        package_id=package.id,
        location_id=location.id,
        channel_id="-100123",
        message_id=456,
        has_media=False,
    )
    db.add(cp)
    db.commit()

    bot = AsyncMock()
    mock_update = AsyncMock(return_value=(1, 0))

    import bot.handlers.partners as partners_mod
    monkeypatch.setattr(partners_mod, "SessionLocal", lambda: db)
    monkeypatch.setattr(partners_mod, "update_package_posts", mock_update)

    post_keys = [(package.id, cp.id)]

    await _bg_update_move_posts(
        bot=bot,
        chat_id=111,
        status_message_id=222,
        post_keys=post_keys,
        p_username="@test_user",
        new_position_label=2,
        location_id=location.id
    )

    mock_update.assert_called_once()
    bot.edit_message_text.assert_called_once()
    _, kwargs = bot.edit_message_text.call_args
    assert kwargs["chat_id"] == 111
    assert kwargs["message_id"] == 222
    assert "Посты обновлены: <b>1</b>" in kwargs["text"]
    assert "@test_user" in kwargs["text"]
    assert "2" in kwargs["text"]


@pytest.mark.asyncio
async def test_location_unbind_package_shows_confirmation(db, location, package, monkeypatch):
    from bot.handlers.admin import location_unbind_package
    from unittest.mock import AsyncMock
    import bot.handlers.admin as admin_mod

    monkeypatch.setattr(admin_mod, "admin_only_cb", AsyncMock(return_value=True))
    monkeypatch.setattr(admin_mod, "SessionLocal", lambda: db)

    callback = AsyncMock()
    callback.data = f"loc_unbind_pkg:{location.id}:{package.id}"
    callback.from_user.id = 111222333
    callback.from_user.username = "test_admin"
    state = AsyncMock()

    await location_unbind_package(callback, state)

    state.set_state.assert_called_once()
    callback.message.edit_text.assert_called_once()
    args, kwargs = callback.message.edit_text.call_args
    text = args[0] if args else kwargs.get("text", "")
    assert "Отвязать пакет" in text
    assert package.name in text


@pytest.mark.asyncio
async def test_location_unbind_package_do(db, location, package, monkeypatch):
    from bot.handlers.admin import location_unbind_package_do
    from database.models import PackageLocation
    from unittest.mock import AsyncMock
    import bot.handlers.admin as admin_mod

    # Add link to DB if not present
    link = db.query(PackageLocation).filter_by(package_id=package.id, location_id=location.id).first()
    if not link:
        link = PackageLocation(package_id=package.id, location_id=location.id, position=0)
        db.add(link)
        db.commit()

    monkeypatch.setattr(admin_mod, "admin_only_cb", AsyncMock(return_value=True))
    monkeypatch.setattr(admin_mod, "SessionLocal", lambda: db)
    monkeypatch.setattr(admin_mod, "notify_log_chat", AsyncMock())

    callback = AsyncMock()
    callback.data = f"loc_unbind_pkg_do:{location.id}:{package.id}"
    callback.from_user.id = 111222333
    callback.from_user.username = "test_admin"
    state = AsyncMock()

    await location_unbind_package_do(callback, state)

    state.clear.assert_called_once()
    callback.message.edit_text.assert_called_once()
    remaining = db.query(PackageLocation).filter_by(package_id=package.id, location_id=location.id).all()
    assert len(remaining) == 0


@pytest.mark.asyncio
async def test_location_unbind_package_cancel(db, location, monkeypatch):
    from bot.handlers.admin import location_unbind_package_cancel
    from unittest.mock import AsyncMock
    import bot.handlers.admin as admin_mod

    monkeypatch.setattr(admin_mod, "SessionLocal", lambda: db)

    callback = AsyncMock()
    callback.data = f"loc_unbind_pkg_cancel:{location.id}"
    callback.from_user.id = 111222333
    callback.from_user.username = "test_admin"
    state = AsyncMock()

    await location_unbind_package_cancel(callback, state)

    state.clear.assert_called_once()
    callback.message.edit_text.assert_called_once()
    args, kwargs = callback.message.edit_text.call_args
    text = args[0] if args else kwargs.get("text", "")
    assert location.name in text
