"""Тесты форматирования постов (userbot/editor.py)."""

import pytest
from datetime import date, timedelta
from unittest.mock import MagicMock

from userbot.editor import (
    format_partner_line, build_post_text, build_post_texts_for_posts,
    _build_text_for_channel_post, _compose_combined_post_text,
    _expand_continuation_posts, _split_combined_post_texts,
    _telegram_text_length, _texts_for_channel_posts,
)
from database.models import ChannelPost, Location, Package, PackageLocation, Partner


def make_partner(username, telegram_id, start_date, is_active=True, position=0, partner_id=0,
                 is_long_term=True):
    p = MagicMock(spec=Partner)
    p.username = username
    p.display_name = None
    p.telegram_id = telegram_id
    p.start_date = start_date
    p.is_active = is_active
    p.position = position
    p.id = partner_id
    p.is_long_term = is_long_term
    p.premium_emoji = ""
    p.is_bold = False
    p.custom_text = ""
    p.is_hidden = False
    return p


def make_package(header="", footer="", name="TestPkg", auto_text=""):
    pkg = MagicMock(spec=Package)
    pkg.header_text = header
    pkg.footer_text = footer
    pkg.name = name
    pkg.partner_line_template = None
    pkg.partners = []
    pkg.id = 0
    pkg.middle_text = ""
    pkg.auto_text = auto_text
    return pkg


# ── format_partner_line ───────────────────────────────────────

def test_format_partner_line_with_id():
    p = make_partner("@user1", 123456789, date(2025, 5, 1))
    line = format_partner_line(p)
    assert "@user1" in line
    assert "123456789" in line
    assert "05.2025" in line


def test_format_partner_line_without_id():
    p = make_partner("@user2", None, date(2026, 1, 1))
    line = format_partner_line(p)
    assert "@user2" in line
    assert "01.2026" in line
    assert "None" not in line


def test_format_partner_line_uses_display_name_without_username():
    p = make_partner("123456789", 123456789, date(2026, 1, 1))
    p.display_name = "Ivan Petrov"

    line = format_partner_line(p)

    assert "Ivan Petrov" in line
    assert "@123456789" not in line


def test_format_partner_line_adds_at_sign():
    p = make_partner("username_without_at", 1, date(2025, 3, 1))
    line = format_partner_line(p)
    assert line.startswith("@username_without_at")


def test_format_partner_line_keeps_at_sign():
    p = make_partner("@already_has_at", 1, date(2025, 3, 1))
    line = format_partner_line(p)
    assert "@@" not in line


def test_format_partner_line_supports_optional_appearance():
    p = make_partner("@premium", 1, date(2025, 3, 1))
    p.premium_emoji = '<tg-emoji emoji-id="123">💎</tg-emoji>'
    p.is_bold = True
    p.custom_text = "проверенный партнёр"

    line = format_partner_line(p)

    assert line.startswith('<tg-emoji emoji-id="123">💎</tg-emoji> <b>@premium</b>')
    assert "03.2025 проверенный партнёр" in line


def test_format_partner_line_old_template_appends_new_fields_compatibly():
    p = make_partner("@premium", 1, date(2025, 3, 1))
    p.premium_emoji = '<tg-emoji emoji-id="123">💎</tg-emoji>'
    p.custom_text = "текст"

    line = format_partner_line(p, "{username}\nID {id} с {date}")

    assert line.startswith('<tg-emoji emoji-id="123">💎</tg-emoji> @premium')
    assert line.endswith("03.2025 текст")


def test_format_partner_line_allows_custom_text_position():
    p = make_partner("@partner", 1, date(2025, 3, 1))
    p.custom_text = "VIP"

    line = format_partner_line(p, "{text}: {username}\n{id} — {date}")

    assert line.startswith("VIP: @partner")
    assert line.endswith("1 — 03.2025")


def test_build_post_text_converts_custom_emoji_for_pyrogram():
    pkg = make_package()
    p = make_partner("@premium", 1, date(2025, 3, 1))
    p.premium_emoji = '<tg-emoji emoji-id="123">💎</tg-emoji>'

    post_text = build_post_text(pkg, [p])
    preview_text = build_post_text(pkg, [p], for_aiogram=True)

    assert '<emoji id="123">💎</emoji>' in post_text
    assert '<tg-emoji emoji-id="123">💎</tg-emoji>' in preview_text


def test_build_post_text_preserves_middle_formatting(db, monkeypatch):
    import userbot.editor as editor_module

    monkeypatch.setattr(editor_module, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    loc = Location(
        name="Formatted middle",
        header_text="HEADER",
        middle_text="<i>Новые</i> <u>партнёры</u>",
        footer_text="FOOTER",
    )
    pkg = Package(name="Pkg")
    db.add_all([loc, pkg])
    db.flush()
    db.add(PackageLocation(package_id=pkg.id, location_id=loc.id, position=0))
    db.flush()
    new_partner = make_partner(
        "@new", 2, date(2026, 5, 1), is_long_term=False
    )

    text = build_post_text(pkg, [new_partner])

    assert "<i>Новые</i>" in text
    assert "<u>партнёры</u>" in text


def test_partner_custom_text_preserves_html_formatting():
    p = make_partner("@partner", 1, date(2025, 3, 1))
    p.custom_text = "<b>жирный</b> <u>подчёркнутый</u>"

    line = format_partner_line(p)

    assert "<b>жирный</b>" in line
    assert "<u>подчёркнутый</u>" in line


def test_package_auto_text_is_inserted_before_username():
    p = make_partner("@partner", 1, date(2025, 3, 1))
    auto_text = '<tg-emoji emoji-id="999">⭐</tg-emoji>'

    line = format_partner_line(p, package_auto_text=auto_text)

    assert line.startswith(f"{auto_text} @partner")
    assert line.endswith("03.2025")


# ── build_post_text ───────────────────────────────────────────

def test_build_post_text_basic():
    pkg = make_package(header="Шапка", footer="Подвал")
    partners = [make_partner("@u1", 1, date(2025, 1, 1))]
    text = build_post_text(pkg, partners)
    assert "Шапка" in text
    assert "Подвал" in text
    assert "@u1" in text


def test_build_post_text_html_in_header():
    pkg = make_package(header="<b>Жирный заголовок</b>")
    partners = []
    text = build_post_text(pkg, partners)
    assert "<b>Жирный заголовок</b>" in text


def test_build_post_text_no_partners():
    pkg = make_package(header="Шапка", footer="Подвал")
    text = build_post_text(pkg, [])
    assert "Шапка" in text
    assert "Подвал" in text


def test_build_post_text_truncates_at_4096():
    pkg = make_package(header="H" * 100, footer="F" * 100)
    # 200 партнёров с длинными именами
    partners = [
        make_partner(f"@very_long_username_{i:04d}", 1000000 + i, date(2025, 1, 1))
        for i in range(200)
    ]
    text = build_post_text(pkg, partners)
    assert len(text) <= 4096


def test_build_post_text_ends_with_dots_on_truncation():
    pkg = make_package(header="H" * 2000, footer="F" * 2000)
    partners = [make_partner("@u", 1, date(2025, 1, 1))]
    text = build_post_text(pkg, partners)
    if len(text) == 4096:
        assert text.endswith("...")


def test_build_post_text_escapes_html_in_username():
    """Username партнёра не должен интерпретироваться как HTML."""
    pkg = make_package(header="Safe header")
    p = make_partner("<script>alert(1)</script>", 1, date(2025, 1, 1))
    text = build_post_text(pkg, [p])
    assert "<script>" not in text
    assert "&lt;script&gt;" in text


def test_telegram_text_length_uses_visible_utf16_text():
    text = '<emoji id="123">💎</emoji><b>A</b>'

    assert len(text) > 20
    assert _telegram_text_length(text) == 3  # emoji = 2 UTF-16 units, A = 1


def test_combined_limit_ignores_html_markup_length():
    emoji = '<emoji id="1234567890123456789">💎</emoji>'
    pkg = make_package(header=emoji * 500, name="Markup")

    text = _compose_combined_post_text([pkg], text_limit=2048)

    assert len(text) > 2048
    assert _telegram_text_length(text) == 1000


def test_build_post_text_order():
    """Порядок: шапка → партнёры → подвал."""
    pkg = make_package(header="AAA", footer="ZZZ")
    p = make_partner("@mid", 1, date(2025, 1, 1))
    text = build_post_text(pkg, [p])
    idx_header = text.index("AAA")
    idx_partner = text.index("@mid")
    idx_footer = text.index("ZZZ")
    assert idx_header < idx_partner < idx_footer


def test_build_post_text_splits_partners_with_middle_text():
    pkg = make_package(header="HEADER", footer="FOOTER")
    pkg.middle_text = "NEW PARTNERS"
    partners = [
        make_partner("@old", 1, date(2025, 1, 1), is_long_term=True),
        make_partner("@new", 2, date(2026, 5, 1), is_long_term=False),
    ]

    text = build_post_text(pkg, partners)

    assert text.index("@old") < text.index("NEW PARTNERS") < text.index("@new")
    assert "\n\nNEW PARTNERS\n@new" in text


def test_build_post_texts_for_posts_duplicates_full_text_when_it_fits():
    pkg = make_package(header="Шапка", footer="Подвал")
    partners = [
        make_partner(f"@user{i}", 1000 + i, date(2025, 1, 1))
        for i in range(3)
    ]

    texts = build_post_texts_for_posts(pkg, partners, post_count=4)

    assert len(texts) == 4
    assert len(set(texts)) == 1
    assert all(text.count("@") == 3 for text in texts)


def test_build_post_texts_for_posts_splits_long_partner_list():
    pkg = make_package(header="Шапка", footer="Подвал")
    partners = [
        make_partner(f"@very_long_username_{i:04d}", 1000000 + i, date(2025, 1, 1))
        for i in range(180)
    ]

    texts = build_post_texts_for_posts(pkg, partners, post_count=3)

    assert len(texts) == 3
    assert all(len(text) <= 4096 for text in texts)
    assert "@very_long_username_0000" in texts[0]
    assert "@very_long_username_0100" in "\n".join(texts)


def test_build_post_texts_for_posts_respects_premium_caption_limit():
    pkg = make_package(header="Шапка", footer="Подвал")
    partners = [
        make_partner(f"@very_long_username_{i:04d}", 1000000 + i, date(2025, 1, 1))
        for i in range(100)
    ]

    texts = build_post_texts_for_posts(
        pkg, partners, post_count=2, text_limit=2048
    )

    assert len(texts) == 2
    assert all(len(text) <= 2048 for text in texts)


def test_compose_combined_post_text_keeps_partners_together():
    p1 = make_package(header="HEADER", footer="FOOTER", name="Pkg1")
    p1.partners = [make_partner("@first", 1, date(2025, 1, 1), position=0, partner_id=1)]
    p2 = make_package(header="SECOND HEADER", footer="SECOND FOOTER", name="Pkg2")
    p2.partners = [make_partner("@second", 2, date(2025, 1, 1), position=0, partner_id=2)]

    text = _compose_combined_post_text([p1, p2])

    assert text.count("HEADER") == 1
    assert "SECOND HEADER" not in text
    assert "SECOND FOOTER" not in text
    assert text.index("HEADER") < text.index("@first") < text.index("@second") < text.index("FOOTER")


def test_split_combined_post_texts_keeps_every_partner_and_footer_once():
    p1 = make_package(header="HEADER", footer="FOOTER", name="Pkg1")
    p1.partners = [
        make_partner(f"@partner_{i:04d}", i, date(2025, 1, 1), position=i)
        for i in range(200)
    ]

    texts = _split_combined_post_texts([p1], None, [2048, 4096])

    assert len(texts) == 2
    assert len(texts[0]) <= 2048
    assert len(texts[1]) <= 4096
    assert texts[0].startswith("HEADER")
    assert "FOOTER" not in texts[0]
    assert texts[1].endswith("FOOTER")
    combined = "\n".join(texts)
    assert sum(combined.count(f"@partner_{i:04d}") for i in range(200)) == 200


def test_shared_package_links_are_one_telegram_post(db, monkeypatch):
    """Четыре package-link записи одного message_id не являются 4 частями."""
    import userbot.editor as editor_module

    monkeypatch.setattr(editor_module, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    location = Location(name="Danang", header_text="HEADER", footer_text="FOOTER")
    db.add(location)
    db.flush()
    links = []
    for index in range(4):
        package = Package(name=f"Package {index}", position=index)
        db.add(package)
        db.flush()
        for partner_index in range(7):
            db.add(Partner(
                package_id=package.id,
                username=f"@partner{index}_{partner_index}_{'x' * 90}",
                telegram_id=1000 + index * 10 + partner_index,
                start_date=date(2025, 1, 1),
                end_date=date.today() + timedelta(days=30),
                is_active=True,
                position=partner_index,
            ))
        for message_id, has_media in [(100, True), (101, False)]:
            link = ChannelPost(
                package_id=package.id,
                location_id=location.id,
                channel_id="@channel",
                message_id=message_id,
                has_media=has_media,
                continuation_group_id="danang:@channel",
                part_order=message_id - 100,
            )
            db.add(link)
            links.append(link)
        mirror_link = ChannelPost(
            package_id=package.id,
            location_id=location.id,
            channel_id="@mirror",
            message_id=5,
            has_media=False,
            continuation_group_id="danang:@mirror",
            part_order=0,
        )
        db.add(mirror_link)
        links.append(mirror_link)
    db.flush()

    texts = _texts_for_channel_posts(links)

    assert len(texts) == 12
    by_message = {
        message_id: {text for link, text in zip(links, texts) if link.message_id == message_id}
        for message_id in (100, 101)
    }
    assert all(len(texts_for_message) == 1 for texts_for_message in by_message.values())
    first, second = (next(iter(by_message[message_id])) for message_id in (100, 101))
    assert first.startswith("HEADER") and "FOOTER" not in first
    assert not second.startswith("HEADER") and second.endswith("FOOTER")
    combined = f"{first}\n{second}"
    assert sum(combined.count(f"@partner{index}_{partner_index}_")
               for index in range(4) for partner_index in range(7)) == 28
    mirror_texts = {
        text for link, text in zip(links, texts) if link.channel_id == "@mirror"
    }
    assert len(mirror_texts) == 1
    mirror = next(iter(mirror_texts))
    assert mirror.startswith("HEADER") and mirror.endswith("FOOTER")
    assert sum(mirror.count(f"@partner{index}_{partner_index}_")
               for index in range(4) for partner_index in range(7)) == 28

    expanded = _expand_continuation_posts([links[0]])
    assert {(post.channel_id, post.message_id) for post in expanded} == {
        ("@channel", 100), ("@channel", 101),
    }


def test_unused_continuation_gets_marker_instead_of_duplicate_footer():
    package = make_package(header="HEADER", footer="FOOTER")
    package.partners = [make_partner("@partner", 1, date(2026, 1, 1))]

    first, second = _split_combined_post_texts(
        [package], None, [2048, 4096]
    )

    assert first.startswith("HEADER")
    assert "@partner" in first
    assert first.endswith("FOOTER")
    assert second == "Продолжение списка не требуется."


def test_format_partner_line_no_username_no_display_name():
    p = make_partner("", None, date(2026, 1, 1))
    p.display_name = None
    line = format_partner_line(p)
    assert "Без имени" not in line
    assert "01.2026" in line


def test_format_partner_line_display_name_only_no_username():
    p = make_partner("", None, date(2026, 1, 1))
    p.display_name = "Ivan Petrov"
    line = format_partner_line(p)
    assert "Ivan Petrov" in line
    assert "01.2026" in line


def test_format_partner_line_no_username_with_id():
    p = make_partner("", 123456789, date(2026, 1, 1))
    p.display_name = None
    line = format_partner_line(p)
    assert "Без имени" not in line
    assert "123456789" in line
    assert "01.2026" in line


# ── date format: only MM.YYYY in posts ────────────────────────

def test_format_partner_line_drops_day_for_mid_month():
    """Любой день месяца → в пост идёт только MM.YYYY, день убирается."""
    p = make_partner("@u1", 1, date(2025, 5, 17))
    line = format_partner_line(p)
    assert "05.2025" in line
    assert "17.05.2025" not in line
    assert "17" not in line  # ни в каком виде


def test_format_partner_line_drops_day_for_end_of_month():
    p = make_partner("@u1", 1, date(2026, 4, 30))
    line = format_partner_line(p)
    assert "04.2026" in line
    assert "30.04.2026" not in line
    assert "30" not in line


def test_format_partner_line_keeps_first_of_month_as_mm_yyyy():
    """Раньше 1-е число месяца сжималось в MM.YYYY — поведение должно
    остаться идентичным и для остальных дней (только MM.YYYY)."""
    p = make_partner("@u1", 1, date(2025, 3, 1))
    line = format_partner_line(p)
    assert "03.2025" in line
    assert "01.03.2025" not in line


# ── spacing: no blank above partners, blank above footer ──────

def test_build_post_text_no_blank_between_header_and_partners():
    """Между шапкой и первым партнёром НЕ должно быть пустой строки."""
    pkg = make_package(header="HEADER", footer="FOOTER")
    partners = [make_partner("@u1", 1, date(2026, 1, 1))]
    text = build_post_text(pkg, partners)
    assert "HEADER\n@u1" in text, f"Ожидался одинарный перенос между шапкой и партнёром, got: {text!r}"
    assert "HEADER\n\n@u1" not in text, f"НЕ должно быть пустой строки между шапкой и партнёром, got: {text!r}"


def test_build_post_text_blank_line_before_footer():
    """Между последним партнёром и подвалом ДОЛЖНА быть пустая строка."""
    pkg = make_package(header="HEADER", footer="FOOTER")
    partners = [make_partner("@u1", 1, date(2026, 1, 1))]
    text = build_post_text(pkg, partners)
    assert text.endswith("01.2026\n\nFOOTER"), f"Ожидался пустая строка перед подвалом, got tail: {text[-40:]!r}"


def test_build_post_text_no_blank_when_no_footer():
    """Без подвала — никаких лишних пустых строк в конце."""
    pkg = make_package(header="HEADER", footer="")
    partners = [make_partner("@u1", 1, date(2026, 1, 1))]
    text = build_post_text(pkg, partners)
    assert text.endswith("01.2026"), f"Ожидался одинарный перенос, got tail: {text!r}"


def test_build_post_text_blank_even_without_header():
    """Даже без шапки — пустая строка между партнёрами и подвалом остаётся."""
    pkg = make_package(header="", footer="FOOTER")
    partners = [make_partner("@u1", 1, date(2026, 1, 1))]
    text = build_post_text(pkg, partners)
    assert text.endswith("01.2026\n\nFOOTER"), f"Ожидалась пустая строка перед подвалом, got tail: {text[-40:]!r}"


# ── build_post_text: location-level template fallback ─────────

def test_build_post_text_uses_location_header_footer(db, monkeypatch):
    """
    Шаблон шапки/подвала хранится на посте (Location), не на пакете.
    Если на пакете header_text/footer_text пустые, build_post_text всё равно
    должен подтянуть их из связанной Location (m2m через package_locations).
    """
    from database.models import Location, Package, PackageLocation, Partner
    from datetime import date, timedelta
    import userbot.editor as editor_module

    class _SessionCtx:
        def __enter__(self_):
            return db

        def __exit__(self_, *args):
            return False

    def _fake_session_local():
        return db

    monkeypatch.setattr(editor_module, "SessionLocal", _fake_session_local)

    loc = Location(
        name="Нячанг",
        emoji="📍",
        header_text="<b>Шапка локации</b>",
        footer_text="Подвал локации",
    )
    db.add(loc)
    db.flush()

    pkg = Package(
        name="LITE",
        header_text="",
        footer_text="",
    )
    db.add(pkg)
    db.flush()

    db.add(PackageLocation(package_id=pkg.id, location_id=loc.id, position=0))
    db.flush()

    db.add(Partner(
        package_id=pkg.id,
        username="@u1",
        telegram_id=1,
        start_date=date(2026, 1, 1),
        end_date=date.today() + timedelta(days=30),
        is_active=True,
        position=0,
    ))
    db.flush()

    text = build_post_text(pkg, [p for p in pkg.partners if p.is_active])

    assert "<b>Шапка локации</b>" in text
    assert "Подвал локации" in text
    assert text.index("Шапка локации") < text.index("@u1") < text.index("Подвал локации")


def test_build_post_text_uses_location_partner_template(db, monkeypatch):
    """Партнёрская строка рендерится по шаблону, заданному на Location."""
    from database.models import Location, Package, PackageLocation, Partner
    from datetime import date, timedelta
    import userbot.editor as editor_module

    class _SessionCtx:
        def __enter__(self_):
            return db

        def __exit__(self_, *args):
            return False

    def _fake_session_local():
        return db

    monkeypatch.setattr(editor_module, "SessionLocal", _fake_session_local)

    loc = Location(
        name="Нячанг",
        header_text="",
        footer_text="",
        partner_line_template="{username} ★ {id}",
    )
    db.add(loc)
    db.flush()

    pkg = Package(name="LITE", header_text="", footer_text="", partner_line_template=None)
    db.add(pkg)
    db.flush()

    db.add(PackageLocation(package_id=pkg.id, location_id=loc.id, position=0))
    db.flush()

    db.add(Partner(
        package_id=pkg.id,
        username="@u1",
        telegram_id=42,
        start_date=date(2026, 1, 1),
        end_date=date.today() + timedelta(days=30),
        is_active=True,
        position=0,
    ))
    db.flush()

    text = build_post_text(pkg, [p for p in pkg.partners if p.is_active])

    assert "@u1 ★ 42" in text
    assert "ID 42 с" not in text  # default template не подмешался


def test_channel_post_uses_its_own_location_template(db, monkeypatch):
    """Один пакет в двух локациях рендерится с оформлением конкретного поста."""
    from datetime import timedelta
    import userbot.editor as editor_module

    monkeypatch.setattr(editor_module, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)

    loc_a = Location(name="Локация A", header_text="HEADER A", footer_text="FOOTER A")
    loc_b = Location(name="Локация B", header_text="HEADER B", footer_text="FOOTER B")
    db.add_all([loc_a, loc_b])
    db.flush()

    pkg = Package(name="Общий пакет", header_text="", footer_text="")
    db.add(pkg)
    db.flush()
    db.add_all([
        PackageLocation(package_id=pkg.id, location_id=loc_a.id, position=0),
        PackageLocation(package_id=pkg.id, location_id=loc_b.id, position=0),
        Partner(
            package_id=pkg.id,
            username="@shared",
            telegram_id=123,
            start_date=date(2026, 1, 1),
            end_date=date.today() + timedelta(days=30),
            is_active=True,
            position=0,
        ),
    ])
    db.flush()

    cp_a = ChannelPost(
        package_id=pkg.id, location_id=loc_a.id,
        channel_id="@chan", message_id=1,
    )
    cp_b = ChannelPost(
        package_id=pkg.id, location_id=loc_b.id,
        channel_id="@chan", message_id=2,
    )
    db.add_all([cp_a, cp_b])
    db.flush()

    text_a = _build_text_for_channel_post(pkg, cp_a, "fallback")
    text_b = _build_text_for_channel_post(pkg, cp_b, "fallback")

    assert "HEADER A" in text_a and "FOOTER A" in text_a
    assert "HEADER B" not in text_a and "FOOTER B" not in text_a
    assert "HEADER B" in text_b and "FOOTER B" in text_b
    assert "HEADER A" not in text_b and "FOOTER A" not in text_b
    assert "@shared" in text_a and "@shared" in text_b


# ── auto_text ─────────────────────────────────────────────────

def test_format_partner_line_with_auto_text():
    p = make_partner("@user1", 123, date(2025, 5, 1))
    line = format_partner_line(p, package_auto_text="💎 VIP")
    assert "@user1" in line
    assert "💎 VIP" in line
    assert line.startswith("💎 VIP @user1")


def test_format_partner_line_auto_text_empty():
    p = make_partner("@user1", 123, date(2025, 5, 1))
    line_without = format_partner_line(p)
    line_with_empty = format_partner_line(p, package_auto_text="")
    assert line_without == line_with_empty


def test_build_post_text_with_auto_text(db, monkeypatch):
    import userbot.editor as editor_module
    monkeypatch.setattr(editor_module, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)

    loc = Location(name="Test", header_text="HEADER", footer_text="FOOTER")
    pkg = Package(name="Pkg", header_text="", footer_text="", auto_text="🌟 TOP")
    db.add_all([loc, pkg])
    db.flush()
    db.add(PackageLocation(package_id=pkg.id, location_id=loc.id, position=0))
    db.flush()

    p = make_partner("@u1", 1, date(2025, 1, 1))
    text = build_post_text(pkg, [p])
    assert "🌟 TOP" in text
    assert "@u1" in text


# ── hidden partners ───────────────────────────────────────────

def test_build_post_text_excludes_hidden_partners():
    pkg = make_package(header="HEADER", footer="FOOTER")
    visible = make_partner("@visible", 1, date(2025, 1, 1), partner_id=1)
    hidden = make_partner("@hidden", 2, date(2025, 1, 1), partner_id=2)
    hidden.is_hidden = True

    text = build_post_text(pkg, [visible, hidden])

    assert "@visible" in text
    assert "@hidden" not in text


def test_build_post_text_all_hidden_shows_empty():
    pkg = make_package(header="HEADER", footer="FOOTER")
    p = make_partner("@hidden", 1, date(2025, 1, 1))
    p.is_hidden = True

    text = build_post_text(pkg, [p])

    assert "HEADER" in text
    assert "FOOTER" in text
    assert "@hidden" not in text
