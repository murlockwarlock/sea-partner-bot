"""Тесты вспомогательных функций хендлеров."""

import pytest
from datetime import date

from bot.handlers.partners import parse_date
from bot.utils import parse_post_link, parse_user_link, is_admin, is_super_admin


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
