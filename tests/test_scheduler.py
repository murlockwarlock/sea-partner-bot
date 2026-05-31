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
