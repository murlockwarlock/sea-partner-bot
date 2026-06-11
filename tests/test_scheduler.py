"""Тесты планировщика (без реального Telegram)."""

import pytest
from datetime import date, timedelta
from unittest.mock import AsyncMock, patch, MagicMock

from database.models import Partner
from database import crud


# ── Helpers ───────────────────────────────────────────────────

def create_partner_raw(db, package_id, username, end_date, is_active=True):
    p = Partner(
        package_id=package_id,
        username=username,
        start_date=date(2024, 1, 1),
        end_date=end_date,
        is_active=is_active,
        position=0,
    )
    db.add(p)
    db.flush()
    return p


# ── Scheduler logic (isolated) ────────────────────────────────

@pytest.mark.asyncio
async def test_scheduler_deactivates_expired(db, package):
    """Планировщик деактивирует партнёров с истёкшей датой."""
    expired = create_partner_raw(
        db, package.id, "@expired", date.today() - timedelta(days=1), is_active=True
    )
    active = create_partner_raw(
        db, package.id, "@active", date.today() + timedelta(days=10), is_active=True
    )
    db.commit()

    # Симулируем логику планировщика
    expired_list = crud.get_expired_partners(db)
    for p in expired_list:
        crud.deactivate_partner(db, p.id)
    db.commit()

    assert not crud.get_partner(db, expired.id).is_active
    assert crud.get_partner(db, active.id).is_active


@pytest.mark.asyncio
async def test_scheduler_reactivates_extended(db, package):
    """Планировщик реактивирует партнёров с обновлённой датой."""
    p = create_partner_raw(
        db, package.id, "@reactivate",
        date.today() + timedelta(days=5), is_active=False
    )
    db.commit()

    reactivatable = crud.get_reactivatable_partners(db)
    assert any(r.id == p.id for r in reactivatable)

    for partner in reactivatable:
        partner.is_active = True
    db.commit()

    assert crud.get_partner(db, p.id).is_active


@pytest.mark.asyncio
async def test_scheduler_does_not_touch_active(db, package):
    """Активные партнёры с датой в будущем остаются нетронутыми."""
    p = create_partner_raw(
        db, package.id, "@safe", date.today() + timedelta(days=100), is_active=True
    )
    db.commit()

    expired_list = crud.get_expired_partners(db)
    for ep in expired_list:
        crud.deactivate_partner(db, ep.id)
    db.commit()

    assert crud.get_partner(db, p.id).is_active


@pytest.mark.asyncio
async def test_scheduler_calls_update_posts(db, package):
    """Планировщик вызывает update_package_posts при наличии изменений."""
    from database.models import ChannelPost
    cp = ChannelPost(package_id=package.id, channel_id="@chan", message_id=1)
    db.add(cp)

    expired = create_partner_raw(
        db, package.id, "@exp", date.today() - timedelta(days=1)
    )
    db.commit()

    with patch("userbot.editor.update_package_posts", new_callable=AsyncMock) as mock_update:
        # Симулируем логику планировщика
        expired_list = crud.get_expired_partners(db)
        affected = set()
        for p in expired_list:
            crud.deactivate_partner(db, p.id)
            affected.add(p.package_id)
        db.commit()

        for pkg_id in affected:
            pkg = crud.get_package(db, pkg_id)
            db.refresh(pkg)
            posts = crud.get_channel_posts(db, pkg_id)
            await mock_update(pkg, posts)

        mock_update.assert_called_once()


@pytest.mark.asyncio
async def test_scheduler_no_changes_no_update(db, package):
    """Планировщик не вызывает update_package_posts если изменений нет."""
    create_partner_raw(db, package.id, "@ok", date.today() + timedelta(days=10))
    db.commit()

    with patch("userbot.editor.update_package_posts", new_callable=AsyncMock) as mock_update:
        expired_list = crud.get_expired_partners(db)
        affected = set()
        for p in expired_list:
            crud.deactivate_partner(db, p.id)
            affected.add(p.package_id)
        db.commit()

        # Нет affected → update не вызывается
        assert len(affected) == 0
        mock_update.assert_not_called()


# ── Multi-admin fan-out (m2m) ─────────────────────────────────

@pytest.mark.asyncio
async def test_send_to_package_admins_fanout_multiple_locations(db, location, package):
    """Пакет в 2 постах с разными админами → оба получают уведомление."""
    from database.models import Location, PackageLocation
    from scheduler import tasks

    location.notification_admin_id = 111
    loc_b = Location(name="Дананг", notification_admin_id=222)
    db.add(loc_b)
    db.flush()
    db.add(PackageLocation(package_id=package.id, location_id=loc_b.id, position=1))
    db.commit()

    bot = MagicMock()
    bot.send_message = AsyncMock()
    await tasks._send_to_package_admins(bot, db, package, "test msg")

    assert bot.send_message.await_count == 2
    sent_ids = {call.kwargs["chat_id"] for call in bot.send_message.await_args_list}
    assert sent_ids == {111, 222}


@pytest.mark.asyncio
async def test_send_to_package_admins_dedup(db, location, package):
    """Один и тот же admin_id в 2 постах → одно сообщение, не два."""
    from database.models import Location, PackageLocation
    from scheduler import tasks

    location.notification_admin_id = 555
    loc_b = Location(name="B", notification_admin_id=555)
    db.add(loc_b)
    db.flush()
    db.add(PackageLocation(package_id=package.id, location_id=loc_b.id, position=1))
    db.commit()

    bot = MagicMock()
    bot.send_message = AsyncMock()
    await tasks._send_to_package_admins(bot, db, package, "test")

    assert bot.send_message.await_count == 1
    assert bot.send_message.await_args.kwargs["chat_id"] == 555


@pytest.mark.asyncio
async def test_send_to_package_admins_fallback_to_package_admin(db, location, package):
    """Пост без админа, у пакета есть → используем пакетный."""
    from scheduler import tasks
    location.notification_admin_id = None
    package.notification_admin_id = 999
    db.commit()

    bot = MagicMock()
    bot.send_message = AsyncMock()
    await tasks._send_to_package_admins(bot, db, package, "test")

    bot.send_message.assert_awaited_once()
    assert bot.send_message.await_args.kwargs["chat_id"] == 999


@pytest.mark.asyncio
async def test_send_to_package_admins_noop_when_nothing_set(db, location, package):
    """Ни у поста, ни у пакета нет admin_id → ничего не шлём."""
    from scheduler import tasks
    location.notification_admin_id = None
    package.notification_admin_id = None
    db.commit()

    bot = MagicMock()
    bot.send_message = AsyncMock()
    await tasks._send_to_package_admins(bot, db, package, "test")

    bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_deactivation_goes_to_log_only(db, location, package):
    """Автоматическое отключение не уходит получателям уведомлений пакета."""
    from database.models import Location, PackageLocation
    from scheduler import tasks

    location.notification_admin_id = 111
    loc_b = Location(name="Дананг", notification_admin_id=222)
    db.add(loc_b)
    db.flush()
    db.add(PackageLocation(package_id=package.id, location_id=loc_b.id, position=1))
    db.commit()

    create_partner_raw(db, package.id, "@exp", date.today() - timedelta(days=1))
    db.commit()

    bot = MagicMock()
    bot.send_message = AsyncMock()
    with patch.object(tasks, "SessionLocal", lambda: db), \
         patch("bot.utils.notify_log_chat", new_callable=AsyncMock), \
         patch("userbot.editor.update_package_posts_detailed", new_callable=AsyncMock) as m_update:
        m_update.return_value = []
        await tasks.check_and_update_partners(bot=bot)

    bot.send_message.assert_not_called()


# ── Delayed removal for verified partners ─────────────────────

def test_verified_partner_not_deactivated_within_grace_period(db, package):
    """Проверенный партнёр НЕ деактивируется в период ожидания."""
    crud.set_setting(db, "verified_months", "1")
    crud.set_setting(db, "verified_removal_days", "10")
    db.commit()

    expired = create_partner_raw(
        db, package.id, "@verified", date.today() - timedelta(days=3), is_active=True
    )
    expired.start_date = date.today() - timedelta(days=60)
    db.commit()

    from database.crud import is_long_term_partner, get_verified_months, get_setting
    months = get_verified_months(db)
    removal_days_str = get_setting(db, "verified_removal_days")
    removal_days = int(removal_days_str) if removal_days_str and removal_days_str.isdigit() else 0

    is_verified = is_long_term_partner(expired.start_date, months=months)
    assert is_verified is True

    days_overdue = (date.today() - expired.end_date).days
    assert days_overdue < removal_days

    expired_list = crud.get_expired_partners(db)
    deactivated = []
    for p in expired_list:
        is_v = is_long_term_partner(p.start_date, months=months)
        if is_v and removal_days > 0:
            d = (date.today() - p.end_date).days
            if d < removal_days:
                continue
        crud.deactivate_partner(db, p.id)
        deactivated.append(p.id)
    db.commit()

    assert expired.id not in deactivated
    assert crud.get_partner(db, expired.id).is_active is True


def test_new_partner_deactivated_immediately(db, package):
    """Непроверенный партнёр деактивируется сразу."""
    crud.set_setting(db, "verified_months", "6")
    crud.set_setting(db, "verified_removal_days", "10")
    db.commit()

    expired = create_partner_raw(
        db, package.id, "@new_expired", date.today() - timedelta(days=1), is_active=True
    )
    expired.start_date = date.today() - timedelta(days=30)
    db.commit()

    from database.crud import is_long_term_partner, get_verified_months, get_setting
    months = get_verified_months(db)
    removal_days_str = get_setting(db, "verified_removal_days")
    removal_days = int(removal_days_str) if removal_days_str and removal_days_str.isdigit() else 0

    is_verified = is_long_term_partner(expired.start_date, months=months)
    assert is_verified is False

    expired_list = crud.get_expired_partners(db)
    deactivated = []
    for p in expired_list:
        is_v = is_long_term_partner(p.start_date, months=months)
        if is_v and removal_days > 0:
            d = (date.today() - p.end_date).days
            if d < removal_days:
                continue
        crud.deactivate_partner(db, p.id)
        deactivated.append(p.id)
    db.commit()

    assert expired.id in deactivated
    assert crud.get_partner(db, expired.id).is_active is False


def test_verified_partner_deactivated_after_grace_period(db, package):
    """Проверенный партнёр деактивируется после grace period."""
    crud.set_setting(db, "verified_months", "1")
    crud.set_setting(db, "verified_removal_days", "5")
    db.commit()

    expired = create_partner_raw(
        db, package.id, "@old_verified", date.today() - timedelta(days=7), is_active=True
    )
    expired.start_date = date.today() - timedelta(days=60)
    db.commit()

    from database.crud import is_long_term_partner, get_verified_months, get_setting
    months = get_verified_months(db)
    removal_days_str = get_setting(db, "verified_removal_days")
    removal_days = int(removal_days_str) if removal_days_str and removal_days_str.isdigit() else 0

    expired_list = crud.get_expired_partners(db)
    deactivated = []
    for p in expired_list:
        is_v = is_long_term_partner(p.start_date, months=months)
        if is_v and removal_days > 0:
            d = (date.today() - p.end_date).days
            if d < removal_days:
                continue
        crud.deactivate_partner(db, p.id)
        deactivated.append(p.id)
    db.commit()

    assert expired.id in deactivated
    assert crud.get_partner(db, expired.id).is_active is False
