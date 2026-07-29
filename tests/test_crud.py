"""Тесты CRUD операций."""

import pytest
from datetime import date, timedelta
from sqlalchemy.exc import IntegrityError
from database import crud
from database.models import Location, Package, Partner, ChannelPost


# ── Locations ─────────────────────────────────────────────────

def test_create_location(db):
    loc = crud.create_location(db, "Дананг", "🏖")
    db.commit()
    assert loc.id is not None
    assert loc.name == "Дананг"
    assert loc.emoji == "🏖"


def test_bot_setting_round_trip(db):
    assert crud.get_setting(db, "log_chat_id") is None
    crud.set_setting(db, "log_chat_id", "-100123")
    db.commit()
    assert crud.get_setting(db, "log_chat_id") == "-100123"
    crud.set_setting(db, "log_chat_id", "")
    db.commit()
    assert crud.get_setting(db, "log_chat_id") == ""


def test_get_locations(db):
    crud.create_location(db, "Нячанг", "🌊")
    crud.create_location(db, "Хошимин", "🏙")
    db.commit()
    locs = crud.get_locations(db)
    assert len(locs) == 2


def test_delete_location_detach_packages(db, location, package, active_partner):
    crud.add_channel_post(
        db, package.id, "@chan", 1, location_id=location.id, has_media=True
    )
    db.commit()
    pkg_id = package.id
    crud.delete_location(db, location.id)
    db.commit()
    assert crud.get_locations(db) == []
    pkg = crud.get_package(db, pkg_id)
    assert pkg is not None
    assert crud.get_package_location_ids(db, pkg_id) == []
    assert crud.get_partners(db, pkg_id) != []
    assert crud.get_channel_posts(db, pkg_id) == []


def test_channel_post_rejects_duplicate_package_message(db, package):
    db.add_all([
        ChannelPost(package_id=package.id, channel_id="@channel", message_id=10),
        ChannelPost(package_id=package.id, channel_id="@channel", message_id=10),
    ])

    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_get_package_primary_location(db, location, package):
    """Возвращает локацию пакета по первой (position) привязке."""
    db.commit()
    loc = crud.get_package_primary_location(db, package.id)
    assert loc is not None
    assert loc.id == location.id


def test_get_package_primary_location_none_for_orphan(db):
    """Пакет без привязок → None (для scheduler/tasks уведомлений это значит «нет локации»)."""
    from database.models import Package
    pkg = Package(name="Без привязки", header_text="", footer_text="")
    db.add(pkg)
    db.commit()
    assert crud.get_package_primary_location(db, pkg.id) is None


def test_get_package_primary_location_picks_lowest_position(db):
    """Если пакет в нескольких локациях — берём с минимальным position."""
    from database.models import Package, PackageLocation, Location

    loc_a = Location(name="A", emoji="🅰️")
    loc_b = Location(name="B", emoji="🅱️")
    db.add_all([loc_a, loc_b])
    db.flush()

    pkg = Package(name="X")
    db.add(pkg)
    db.flush()

    db.add_all([
        PackageLocation(package_id=pkg.id, location_id=loc_a.id, position=5),
        PackageLocation(package_id=pkg.id, location_id=loc_b.id, position=1),
    ])
    db.commit()

    primary = crud.get_package_primary_location(db, pkg.id)
    assert primary is not None
    assert primary.id == loc_b.id  # position=1 < position=5


# ── get_package_notification_admin_ids ────────────────────────

def test_notification_admins_one_location(db, location, package):
    """Одна локация с админом → список из одного id."""
    location.notification_admin_id = 111
    db.commit()
    assert crud.get_package_notification_admin_ids(db, package.id) == [111]


def test_notification_admins_multiple_locations_each_has_admin(db):
    """Пакет в двух постах, у каждого свой админ → оба в списке, в порядке position."""
    from database.models import Package, PackageLocation, Location

    loc_a = Location(name="A", notification_admin_id=100)
    loc_b = Location(name="B", notification_admin_id=200)
    db.add_all([loc_a, loc_b])
    db.flush()

    pkg = Package(name="X")
    db.add(pkg)
    db.flush()
    db.add_all([
        PackageLocation(package_id=pkg.id, location_id=loc_a.id, position=2),
        PackageLocation(package_id=pkg.id, location_id=loc_b.id, position=0),
    ])
    db.commit()

    admins = crud.get_package_notification_admin_ids(db, package_id := pkg.id)
    assert admins == [200, 100]  # position=0 (B) первый, потом position=2 (A)


def test_notification_admins_dedup(db):
    """Два поста с одним и тем же admin_id → один telegram_id в списке."""
    from database.models import Package, PackageLocation, Location

    loc_a = Location(name="A", notification_admin_id=555)
    loc_b = Location(name="B", notification_admin_id=555)
    db.add_all([loc_a, loc_b])
    db.flush()

    pkg = Package(name="X")
    db.add(pkg)
    db.flush()
    db.add_all([
        PackageLocation(package_id=pkg.id, location_id=loc_a.id, position=0),
        PackageLocation(package_id=pkg.id, location_id=loc_b.id, position=1),
    ])
    db.commit()

    assert crud.get_package_notification_admin_ids(db, pkg.id) == [555]


def test_notification_admins_location_with_no_admin_falls_back_to_package(db):
    """Пост без админа + у пакета свой → используем пакетный."""
    from database.models import Package, PackageLocation, Location

    loc = Location(name="A", notification_admin_id=None)
    db.add(loc)
    db.flush()
    pkg = Package(name="X", notification_admin_id=999)
    db.add(pkg)
    db.flush()
    db.add(PackageLocation(package_id=pkg.id, location_id=loc.id, position=0))
    db.commit()

    assert crud.get_package_notification_admin_ids(db, pkg.id) == [999]


def test_notification_recipients_include_location_and_package(db):
    """Получатели поста и пакета получают уведомление независимо."""
    from database.models import Package, PackageLocation, Location

    loc = Location(name="A", notification_admin_id=111)
    db.add(loc)
    db.flush()
    pkg = Package(name="X", notification_admin_id=999)
    db.add(pkg)
    db.flush()
    db.add(PackageLocation(package_id=pkg.id, location_id=loc.id, position=0))
    db.commit()

    assert crud.get_package_notification_admin_ids(db, pkg.id) == [111, 999]


def test_notification_admins_no_links_no_admin(db):
    """Пакет без привязок и без своего admin_id → пустой список."""
    from database.models import Package
    pkg = Package(name="X")
    db.add(pkg)
    db.commit()
    assert crud.get_package_notification_admin_ids(db, pkg.id) == []


def test_notification_recipient_ignored_for_unlinked_package(db):
    from database.models import Package

    pkg = Package(name="X", notification_admin_id=-100123)
    db.add(pkg)
    db.commit()

    assert crud.get_package_notification_admin_ids(db, pkg.id) == []


# ── Packages ──────────────────────────────────────────────────

def test_create_package(db, location):
    pkg = crud.create_package(db, location.id, "Недвижимость", "🏠",
                               header="Шапка", footer="Подвал")
    db.commit()
    assert pkg.id is not None
    assert pkg.header_text == "Шапка"
    assert pkg.footer_text == "Подвал"


def test_package_position_auto_increment(db, location):
    p1 = crud.create_package(db, location.id, "Пакет1")
    p2 = crud.create_package(db, location.id, "Пакет2")
    p3 = crud.create_package(db, location.id, "Пакет3")
    db.commit()
    positions = [
        crud.get_package_location(db, p.id, location.id).position
        for p in (p1, p2, p3)
    ]
    assert positions == [0, 1, 2]


def test_update_package_template(db, package):
    crud.update_package_template(db, package.id, header="Новая шапка", footer="Новый подвал")
    db.commit()
    pkg = crud.get_package(db, package.id)
    assert pkg.header_text == "Новая шапка"
    assert pkg.footer_text == "Новый подвал"


def test_get_package_by_source_pg_id_does_not_match_local_id(db, location):
    local_pkg = crud.create_package(db, location.id, "Локальный")
    pg_pkg = crud.create_package(db, location.id, "Из PG", source_pg_id=51)
    db.commit()

    assert crud.get_package_by_source_pg_id(db, local_pkg.id) is None
    assert crud.get_package_by_source_pg_id(db, 51).id == pg_pkg.id


# ── Partners ──────────────────────────────────────────────────

def test_create_partner(db, package):
    p = crud.create_partner(
        db, package.id, "@user1", 111,
        date(2025, 1, 1), date(2026, 12, 31)
    )
    db.commit()
    assert p.id is not None
    assert p.username == "@user1"
    assert p.is_active is True
    assert p.position == 0


def test_partner_position_auto(db, package):
    p1 = crud.create_partner(db, package.id, "@u1", None, date(2025, 1, 1), date(2026, 1, 1))
    p2 = crud.create_partner(db, package.id, "@u2", None, date(2025, 1, 1), date(2026, 1, 1))
    db.commit()
    assert p1.position == 0
    assert p2.position == 1


def test_partner_positions_are_independent_between_maturity_groups(db, package):
    old = crud.create_partner(
        db, package.id, "@old", None, date(2025, 1, 1), date(2027, 1, 1)
    )
    new = crud.create_partner(
        db, package.id, "@new", None, date.today(), date(2027, 1, 1)
    )
    db.commit()

    assert old.is_long_term is True
    assert new.is_long_term is False
    assert old.position == 0
    assert new.position == 0


def test_start_date_crossing_threshold_moves_partner_to_group_end(db, package):
    first = crud.create_partner(
        db, package.id, "@first", None, date(2025, 1, 1), date(2027, 1, 1)
    )
    moving = crud.create_partner(
        db, package.id, "@moving", None, date.today(), date(2027, 1, 1)
    )
    db.flush()

    crud.update_partner_start_date(db, moving.id, date(2025, 2, 1))
    db.commit()

    assert first.position == 0
    assert moving.is_long_term is True
    assert moving.position == 1


def test_group_transition_does_not_count_partner_itself(db, package):
    moving = crud.create_partner(
        db, package.id, "@moving", None, date.today(), date(2027, 1, 1)
    )
    moving.position = 99
    db.flush()

    crud.update_partner_start_date(db, moving.id, date(2025, 1, 1))
    db.commit()

    assert moving.is_long_term is True
    assert moving.position == 0


def test_partnership_maturity_uses_calendar_months():
    assert crud.partnership_maturity_date(date(2025, 8, 31)) == date(2026, 2, 28)


def test_update_partner_appearance(db, package):
    partner = crud.create_partner(
        db, package.id, "@styled", None, date(2025, 1, 1), date(2027, 1, 1)
    )
    crud.update_partner_appearance(
        db, partner.id,
        premium_emoji='<tg-emoji emoji-id="123">💎</tg-emoji>',
        is_bold=True,
        custom_text="VIP",
    )
    db.commit()

    assert partner.premium_emoji.endswith("</tg-emoji>")
    assert partner.is_bold is True
    assert partner.custom_text == "VIP"


def test_get_expired_partners(db, package, expired_partner, active_partner):
    db.commit()
    expired = crud.get_expired_partners(db)
    ids = [p.id for p in expired]
    assert expired_partner.id in ids
    assert active_partner.id not in ids


def test_get_reactivatable_partners(db, package):
    # Неактивный, но дата в будущем
    p = Partner(
        package_id=package.id, username="@reactivate",
        start_date=date(2024, 1, 1),
        end_date=date.today() + timedelta(days=10),
        is_active=False, position=0,
    )
    db.add(p)
    db.commit()
    result = crud.get_reactivatable_partners(db)
    assert any(r.id == p.id for r in result)


def test_update_end_date_reactivates(db, package):
    p = crud.create_partner(
        db, package.id, "@expired", None,
        date(2024, 1, 1), date.today() - timedelta(days=5)
    )
    p.is_active = False
    db.commit()

    crud.update_partner_end_date(db, p.id, date.today() + timedelta(days=30))
    db.commit()

    updated = crud.get_partner(db, p.id)
    assert updated.is_active is True


def test_update_start_date_marks_manual_override(db, active_partner):
    new_start = date(2026, 5, 1)

    crud.update_partner_start_date(db, active_partner.id, new_start)
    db.commit()

    updated = crud.get_partner(db, active_partner.id)
    assert updated.start_date == new_start
    assert updated.manual_start_date is True
    assert updated.end_date == active_partner.end_date


def test_deactivate_partner(db, active_partner):
    crud.deactivate_partner(db, active_partner.id)
    db.commit()
    p = crud.get_partner(db, active_partner.id)
    assert p.is_active is False


def test_delete_partner(db, active_partner):
    partner_id = active_partner.id
    crud.delete_partner(db, partner_id)
    db.commit()
    assert crud.get_partner(db, partner_id) is None


def test_move_partner_reorders(db, package):
    p1 = crud.create_partner(db, package.id, "@u1", None, date(2025,1,1), date(2026,1,1))
    p2 = crud.create_partner(db, package.id, "@u2", None, date(2025,1,1), date(2026,1,1))
    p3 = crud.create_partner(db, package.id, "@u3", None, date(2025,1,1), date(2026,1,1))
    db.commit()

    # Перемещаем p3 на позицию 0
    crud.move_partner(db, p3.id, 0)
    db.commit()

    partners = crud.get_partners(db, package.id)
    assert partners[0].username == "@u3"
    assert partners[1].username == "@u1"
    assert partners[2].username == "@u2"


def test_move_partner_to_end(db, package):
    p1 = crud.create_partner(db, package.id, "@u1", None, date(2025,1,1), date(2026,1,1))
    p2 = crud.create_partner(db, package.id, "@u2", None, date(2025,1,1), date(2026,1,1))
    p3 = crud.create_partner(db, package.id, "@u3", None, date(2025,1,1), date(2026,1,1))
    db.commit()

    crud.move_partner(db, p1.id, 100)  # За пределами — в конец
    db.commit()

    partners = crud.get_partners(db, package.id)
    assert partners[-1].username == "@u1"


# ── ChannelPost ───────────────────────────────────────────────

def test_add_channel_post(db, package):
    cp = crud.add_channel_post(db, package.id, "@test_channel", 12345, has_media=False)
    db.commit()
    assert cp.id is not None
    assert cp.channel_id == "@test_channel"
    assert cp.has_media is False


def test_get_channel_post_by_msg(db, package):
    crud.add_channel_post(db, package.id, "@chan", 999)
    db.commit()
    found = crud.get_channel_post_by_msg(db, "@chan", 999)
    assert found is not None
    assert found.message_id == 999


def test_get_channel_posts_by_msg_returns_all_bound_packages(db, location):
    p1 = crud.create_package(db, location.id, "Пакет 1")
    p2 = crud.create_package(db, location.id, "Пакет 2")
    db.commit()
    crud.add_channel_post(db, p1.id, "@chan", 999)
    crud.add_channel_post(db, p2.id, "@chan", 999)
    db.commit()

    found = crud.get_channel_posts_by_msg(db, "@chan", 999)
    assert [cp.package_id for cp in found] == [p1.id, p2.id]


def test_attach_package_to_location_syncs_existing_location_posts(db, location):
    p1 = crud.create_package(db, location.id, "Пакет 1")
    crud.add_channel_post(
        db, p1.id, "@chan", 999, location_id=location.id, has_media=True
    )
    p2 = crud.create_package(db, name="Пакет 2")
    db.commit()

    crud.attach_package_to_location(db, p2.id, location.id)
    db.commit()

    posts = crud.get_channel_posts(db, p2.id)
    assert len(posts) == 1
    assert posts[0].location_id == location.id
    assert posts[0].channel_id == "@chan"
    assert posts[0].message_id == 999
    assert posts[0].has_media is True


def test_attach_package_to_location_sync_is_idempotent(db, location):
    p1 = crud.create_package(db, location.id, "Пакет 1")
    crud.add_channel_post(db, p1.id, "@chan", 999, location_id=location.id)
    p2 = crud.create_package(db, name="Пакет 2")
    db.commit()

    crud.attach_package_to_location(db, p2.id, location.id)
    crud.attach_package_to_location(db, p2.id, location.id)
    db.commit()

    posts = crud.get_channel_posts(db, p2.id)
    assert [(cp.channel_id, cp.message_id) for cp in posts] == [("@chan", 999)]


def test_attach_package_appends_partners_to_group_ends(db, location):
    existing_pkg = crud.create_package(db, location.id, "Существующий")
    old = crud.create_partner(
        db, existing_pkg.id, "@old", 1,
        date(2025, 1, 1), date.today() + timedelta(days=30),
    )
    new = crud.create_partner(
        db, existing_pkg.id, "@new", 2,
        date.today(), date.today() + timedelta(days=30),
    )
    old.position = 4
    new.position = 7

    attached_pkg = crud.create_package(db, name="Новый пакет")
    attached_old = crud.create_partner(
        db, attached_pkg.id, "@attached_old", 3,
        date(2025, 1, 1), date.today() + timedelta(days=30),
    )
    attached_new = crud.create_partner(
        db, attached_pkg.id, "@attached_new", 4,
        date.today(), date.today() + timedelta(days=30),
    )
    attached_old.position = 0
    attached_new.position = 0
    db.commit()

    crud.attach_package_to_location(db, attached_pkg.id, location.id)
    db.commit()

    assert attached_old.position == 5
    assert attached_new.position == 8


def test_detach_package_from_location_removes_location_posts(db, location):
    p1 = crud.create_package(db, location.id, "Пакет 1")
    p2 = crud.create_package(db, location.id, "Пакет 2")
    crud.add_channel_post(db, p1.id, "@chan", 999, location_id=location.id)
    crud.add_channel_post(db, p2.id, "@chan", 999, location_id=location.id)
    db.commit()

    crud.detach_package_from_location(db, p2.id, location.id)
    db.commit()

    assert crud.get_channel_posts(db, p2.id) == []
    assert len(crud.get_channel_posts(db, p1.id)) == 1


def test_location_channel_posts_do_not_cross_shared_package(db, location):
    from database.models import Location, PackageLocation

    other = Location(name="Другой пост")
    db.add(other)
    db.flush()
    shared = crud.create_package(db, location.id, "Общий пакет")
    db.add(PackageLocation(package_id=shared.id, location_id=other.id, position=0))
    crud.add_channel_post(
        db, shared.id, "@chan", 999, location_id=location.id, has_media=True
    )
    db.commit()

    assert len(crud.get_location_channel_posts(db, location.id)) == 1
    assert crud.get_location_channel_posts(db, other.id) == []


def test_remove_channel_post(db, package):
    cp = crud.add_channel_post(db, package.id, "@chan", 1)
    db.commit()
    crud.remove_channel_post(db, cp.id)
    db.commit()
    posts = crud.get_channel_posts(db, package.id)
    assert len(posts) == 0


# ── Admin ─────────────────────────────────────────────────────

def test_add_admin(db):
    a = crud.add_admin(db, 123456, "admin_user", "Test Admin", added_by_id=1)
    db.commit()
    assert a.telegram_id == 123456
    assert a.username == "admin_user"


def test_add_admin_idempotent(db):
    crud.add_admin(db, 123456, "admin_user")
    db.commit()
    crud.add_admin(db, 123456, "admin_user_updated")
    db.commit()
    admins = crud.get_admins(db)
    assert len(admins) == 1


def test_remove_admin(db, admin_user):
    db.commit()
    crud.remove_admin(db, admin_user.telegram_id)
    db.commit()
    assert not crud.is_admin_in_db(db, admin_user.telegram_id)


def test_is_admin_in_db(db, admin_user):
    db.commit()
    assert crud.is_admin_in_db(db, admin_user.telegram_id)
    assert not crud.is_admin_in_db(db, 999999999)


# ── EditHistory ───────────────────────────────────────────────

def test_history_logged_on_create_partner(db, package):
    crud.create_partner(db, package.id, "@logged", 1,
                        date(2025,1,1), date(2026,1,1),
                        admin_id=42, admin_username="@boss")
    db.commit()
    history = crud.get_history(db, package_id=package.id)
    assert len(history) >= 1
    entry = history[0]
    assert entry.entity_type == "partner"
    assert entry.action == "create"
    assert entry.admin_id == 42


def test_history_logged_on_deactivate(db, active_partner):
    db.commit()
    crud.deactivate_partner(db, active_partner.id, admin_id=99)
    db.commit()
    history = crud.get_history(db, package_id=active_partner.package_id)
    actions = [h.action for h in history]
    assert "deactivate" in actions


def test_history_logged_on_delete_partner(db, active_partner):
    pkg_id = active_partner.package_id
    db.commit()
    crud.delete_partner(db, active_partner.id, admin_id=7)
    db.commit()
    history = crud.get_history(db, package_id=pkg_id)
    actions = [h.action for h in history]
    assert "delete" in actions


def test_history_count(db, package):
    crud.create_partner(db, package.id, "@a", None, date(2025,1,1), date(2026,1,1))
    crud.create_partner(db, package.id, "@b", None, date(2025,1,1), date(2026,1,1))
    db.commit()
    count = crud.get_history_count(db, package_id=package.id)
    assert count >= 2


# ── Verified months ───────────────────────────────────────────

def test_get_verified_months_default(db):
    assert crud.get_verified_months(db) == 6


def test_get_verified_months_custom(db):
    crud.set_setting(db, "verified_months", "3")
    db.commit()
    assert crud.get_verified_months(db) == 3


def test_partnership_maturity_date_custom_months():
    assert crud.partnership_maturity_date(date(2025, 1, 1), months=3) == date(2025, 4, 1)
    assert crud.partnership_maturity_date(date(2025, 1, 1), months=12) == date(2026, 1, 1)


def test_is_long_term_partner_custom_months():
    today = date(2025, 7, 1)
    start = date(2025, 1, 1)
    assert crud.is_long_term_partner(start, today=today, months=6) is True
    assert crud.is_long_term_partner(start, today=today, months=12) is False


def test_reconcile_uses_configured_months(db, package):
    crud.set_setting(db, "verified_months", "3")
    db.commit()
    p = crud.create_partner(db, package.id, "@test", None, date(2025, 1, 1), date(2027, 1, 1))
    db.commit()
    assert p.is_long_term is True


# ── first_seen_date ──────────────────────────────────────────

def test_create_partner_sets_first_seen_date(db, package):
    p = crud.create_partner(db, package.id, "@user", 111, date(2025, 1, 1), date(2026, 1, 1))
    db.commit()
    assert p.first_seen_date == date(2025, 1, 1)


def test_create_partner_preserves_first_seen_date(db, package):
    p1 = crud.create_partner(db, package.id, "@user", 111, date(2025, 1, 1), date(2026, 1, 1))
    db.commit()
    assert p1.first_seen_date == date(2025, 1, 1)

    pkg2 = crud.create_package(db, name="Пакет 2")
    db.commit()
    p2 = crud.create_partner(db, pkg2.id, "@user", 111, date(2025, 6, 1), date(2026, 6, 1))
    db.commit()
    assert p2.first_seen_date == date(2025, 1, 1)
    assert p2.start_date == date(2025, 1, 1)


# ── is_hidden ────────────────────────────────────────────────

def test_partner_hidden_default_false(db, package):
    p = crud.create_partner(db, package.id, "@user", None, date(2025, 1, 1), date(2026, 1, 1))
    db.commit()
    assert p.is_hidden is False


def test_toggle_partner_hidden(db, package):
    p = crud.create_partner(db, package.id, "@user", None, date(2025, 1, 1), date(2026, 1, 1))
    db.commit()
    assert p.is_hidden is False

    crud.toggle_partner_hidden(db, p.id)
    db.commit()
    assert p.is_hidden is True

    crud.toggle_partner_hidden(db, p.id)
    db.commit()
    assert p.is_hidden is False


def test_get_partners_excludes_hidden_by_default(db, package):
    visible = crud.create_partner(db, package.id, "@visible", None, date(2025, 1, 1), date(2026, 1, 1))
    hidden = crud.create_partner(db, package.id, "@hidden", None, date(2025, 1, 1), date(2026, 1, 1))
    hidden.is_hidden = True
    db.commit()

    partners = crud.get_partners(db, package.id)
    assert len(partners) == 1
    assert partners[0].id == visible.id


def test_get_partners_includes_hidden_when_requested(db, package):
    crud.create_partner(db, package.id, "@visible", None, date(2025, 1, 1), date(2026, 1, 1))
    hidden = crud.create_partner(db, package.id, "@hidden", None, date(2025, 1, 1), date(2026, 1, 1))
    hidden.is_hidden = True
    db.commit()

    partners = crud.get_partners(db, package.id, include_hidden=True)
    assert len(partners) == 2


def test_get_hidden_partners(db, package):
    crud.create_partner(db, package.id, "@visible", None, date(2025, 1, 1), date(2026, 1, 1))
    hidden = crud.create_partner(db, package.id, "@hidden", None, date(2025, 1, 1), date(2026, 1, 1))
    hidden.is_hidden = True
    db.commit()

    hidden_list = crud.get_hidden_partners(db, package.id)
    assert len(hidden_list) == 1
    assert hidden_list[0].id == hidden.id


# ── find_partner_global ──────────────────────────────────────

def test_find_partner_global_by_telegram_id(db, package):
    crud.create_partner(db, package.id, "@user", 111, date(2025, 1, 1), date(2026, 1, 1))
    db.commit()
    found = crud.find_partner_global(db, telegram_id=111)
    assert found is not None
    assert found.telegram_id == 111


def test_find_partner_global_by_username(db, package):
    crud.create_partner(db, package.id, "@user", 111, date(2025, 1, 1), date(2026, 1, 1))
    db.commit()
    found = crud.find_partner_global(db, username="@user")
    assert found is not None


def test_find_partner_global_not_found(db):
    assert crud.find_partner_global(db, telegram_id=999) is None


# ── manual_username ──────────────────────────────────────────

def test_create_partner_manual_username_true_for_name(db, package):
    p = crud.create_partner(db, package.id, "Иван Иванов", None, date(2025, 1, 1), date(2026, 1, 1))
    db.commit()
    assert p.manual_username is True


def test_create_partner_manual_username_false_for_at_username(db, package):
    p = crud.create_partner(db, package.id, "@real_user", 111, date(2025, 1, 1), date(2026, 1, 1))
    db.commit()
    assert p.manual_username is False


def test_update_partner_username_marks_manual(db, package):
    p = crud.create_partner(
        db, package.id, "123456", 123456,
        date(2025, 1, 1), date(2026, 1, 1),
    )
    crud.update_partner_username(db, p.id, "@manual_name")
    db.commit()

    assert p.username == "@manual_name"
    assert p.manual_username is True


def test_update_partner_username_updates_all_packages(db, package):
    p1 = crud.create_partner(
        db, package.id, "123456", 123456,
        date(2025, 1, 1), date(2026, 1, 1),
    )
    pkg2 = crud.create_package(db, name="Пакет 2")
    p2 = crud.create_partner(
        db, pkg2.id, "123456", 123456,
        date(2025, 2, 1), date(2026, 2, 1),
    )

    crud.update_partner_username(db, p1.id, "@manual_name")
    db.commit()

    assert p1.username == "@manual_name"
    assert p2.username == "@manual_name"
    assert p1.manual_username is True
    assert p2.manual_username is True


# ── auto_text ────────────────────────────────────────────────

def test_package_auto_text_default_empty(db, package):
    assert package.auto_text == "" or package.auto_text is None


def test_package_auto_text_set(db, package):
    package.auto_text = "💎 VIP"
    db.commit()
    pkg = crud.get_package(db, package.id)
    assert pkg.auto_text == "💎 VIP"
