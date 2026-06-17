from datetime import date, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database.models import Package, Partner
from database import crud, postgres_sync


def test_pg_sync_archives_stale_package_and_restores_position_on_return(db, monkeypatch):
    pg_engine = create_engine("sqlite:///:memory:")
    postgres_sync.BasePG.metadata.create_all(pg_engine)
    PgSession = sessionmaker(bind=pg_engine)
    pg = PgSession()
    pg.add_all([
        postgres_sync.OldPackage(id=7, name="LITE"),
        postgres_sync.OldPackage(id=8, name="PRO"),
        postgres_sync.OldPartner(
            user_id=5919745176,
            chat_id=-1001,
            package_id=8,
            username="HappyHomeAsiaAgency",
            full_name="Happy Home Agency",
            activated_at=datetime.now() - timedelta(days=20),
            expires_at=datetime.now() + timedelta(days=30),
        ),
    ])
    pg.commit()
    pg.close()
    monkeypatch.setattr(postgres_sync, "SessionLocal_PG", PgSession)

    lite = Package(name="LITE", source_pg_id=7)
    pro = Package(name="PRO", source_pg_id=8)
    db.add_all([lite, pro])
    db.flush()
    stale = Partner(
        package_id=lite.id,
        username="@HappyHomeAsiaAgency",
        telegram_id=5919745176,
        start_date=date(2026, 3, 25),
        end_date=date.today() - timedelta(days=30),
        is_active=False,
        position=17,
        added_by_admin_id=1,
    )
    current = Partner(
        package_id=pro.id,
        username="@HappyHomeAsiaAgency",
        telegram_id=5919745176,
        start_date=date.today() - timedelta(days=20),
        end_date=date.today() - timedelta(days=1),
        is_active=False,
        position=0,
        added_by_admin_id=1,
    )
    manual = Partner(
        package_id=lite.id,
        username="@manual",
        telegram_id=123,
        start_date=date.today(),
        end_date=date.today() + timedelta(days=10),
        is_active=True,
        position=1,
        added_by_admin_id=99,
    )
    db.add_all([stale, current, manual])
    db.commit()

    result = postgres_sync.sync_partners_from_pg(db)

    assert result["error"] is None
    assert result["deleted"] == 1
    assert result["updated"] == 1
    archived = db.query(Partner).filter(Partner.id == stale.id).one()
    assert archived.is_source_present is False
    assert archived.is_active is False
    assert archived.position == 17
    assert db.query(Partner).filter(Partner.id == manual.id).first() is not None
    refreshed = db.query(Partner).filter(Partner.id == current.id).one()
    assert refreshed.is_active is True
    assert refreshed.end_date > date.today()
    assert sorted(result["affected_package_ids"]) == sorted([lite.id, pro.id])

    pg = PgSession()
    pg.add(postgres_sync.OldPartner(
        user_id=5919745176,
        chat_id=-1002,
        package_id=7,
        username="HappyHomeAsiaAgency",
        full_name="Happy Home Agency",
        activated_at=datetime.now() - timedelta(days=20),
        expires_at=datetime.now() + timedelta(days=60),
    ))
    pg.commit()
    pg.close()

    result = postgres_sync.sync_partners_from_pg(db)

    restored = db.query(Partner).filter(Partner.id == stale.id).one()
    assert result["deleted"] == 0
    assert restored.is_source_present is True
    assert restored.is_active is True
    assert restored.position == 17


def test_pg_sync_replaces_placeholder_username_when_real_username_appears(db, monkeypatch):
    pg_engine = create_engine("sqlite:///:memory:")
    postgres_sync.BasePG.metadata.create_all(pg_engine)
    PgSession = sessionmaker(bind=pg_engine)
    pg = PgSession()
    pg.add(postgres_sync.OldPackage(id=8, name="PRO"))
    pg.add(postgres_sync.OldPartner(
        user_id=123456789,
        chat_id=-1001,
        package_id=8,
        username="real_username",
        full_name="Real User",
        activated_at=datetime(2025, 1, 1),
        expires_at=datetime.now() + timedelta(days=30),
    ))
    pg.commit()
    pg.close()
    monkeypatch.setattr(postgres_sync, "SessionLocal_PG", PgSession)

    package = Package(name="PRO", source_pg_id=8)
    db.add(package)
    db.flush()
    partner = Partner(
        package_id=package.id,
        username="123456789",
        telegram_id=123456789,
        start_date=date(2025, 1, 1),
        first_seen_date=date(2025, 1, 1),
        end_date=date.today() + timedelta(days=10),
        is_active=True,
        manual_username=True,
        added_by_admin_id=1,
    )
    db.add(partner)
    db.commit()

    result = postgres_sync.sync_partners_from_pg(db)

    assert result["error"] is None
    assert partner.username == "@real_username"
    assert partner.manual_username is False


def test_pg_sync_preserves_manual_username_when_real_username_appears(db, monkeypatch):
    pg_engine = create_engine("sqlite:///:memory:")
    postgres_sync.BasePG.metadata.create_all(pg_engine)
    PgSession = sessionmaker(bind=pg_engine)
    pg = PgSession()
    pg.add(postgres_sync.OldPackage(id=8, name="PRO"))
    pg.add(postgres_sync.OldPartner(
        user_id=123456789,
        chat_id=-1001,
        package_id=8,
        username="real_username",
        full_name="Real User",
        activated_at=datetime(2025, 1, 1),
        expires_at=datetime.now() + timedelta(days=30),
    ))
    pg.commit()
    pg.close()
    monkeypatch.setattr(postgres_sync, "SessionLocal_PG", PgSession)

    package = Package(name="PRO", source_pg_id=8)
    db.add(package)
    db.flush()
    partner = Partner(
        package_id=package.id,
        username="@manual_name",
        telegram_id=123456789,
        start_date=date(2025, 1, 1),
        first_seen_date=date(2025, 1, 1),
        end_date=date.today() + timedelta(days=10),
        is_active=True,
        manual_username=True,
        added_by_admin_id=1,
    )
    db.add(partner)
    db.commit()

    result = postgres_sync.sync_partners_from_pg(db)

    assert result["error"] is None
    assert partner.username == "@manual_name"
    assert partner.manual_username is True


def test_pg_sync_transfer_preserves_manual_username_start_and_position(db, monkeypatch):
    pg_engine = create_engine("sqlite:///:memory:")
    postgres_sync.BasePG.metadata.create_all(pg_engine)
    PgSession = sessionmaker(bind=pg_engine)
    pg = PgSession()
    pg.add_all([
        postgres_sync.OldPackage(id=7, name="LITE"),
        postgres_sync.OldPackage(id=8, name="PRO"),
        postgres_sync.OldPartner(
            user_id=555,
            chat_id=-1001,
            package_id=8,
            username="pg_username",
            full_name="Transfer User",
            activated_at=datetime(2026, 5, 1),
            expires_at=datetime.now() + timedelta(days=30),
        ),
    ])
    pg.commit()
    pg.close()
    monkeypatch.setattr(postgres_sync, "SessionLocal_PG", PgSession)

    lite = Package(name="LITE", source_pg_id=7)
    pro = Package(name="PRO", source_pg_id=8)
    db.add_all([lite, pro])
    db.flush()
    archived = Partner(
        package_id=lite.id,
        username="@manual_transfer",
        telegram_id=555,
        start_date=date(2025, 11, 1),
        first_seen_date=date(2025, 11, 1),
        end_date=date.today() - timedelta(days=40),
        is_active=False,
        is_source_present=False,
        position=6,
        manual_username=True,
        added_by_admin_id=1,
    )
    db.add(archived)
    db.commit()

    result = postgres_sync.sync_partners_from_pg(db)

    assert result["error"] is None
    created = db.query(Partner).filter(
        Partner.package_id == pro.id,
        Partner.telegram_id == 555,
    ).one()
    assert created.username == "@manual_transfer"
    assert created.manual_username is True
    assert created.start_date == date(2025, 11, 1)
    assert created.first_seen_date == date(2025, 11, 1)
    assert created.position == 6


def test_pg_sync_keeps_verified_partner_active_within_removal_grace(db, monkeypatch):
    crud.set_setting(db, "verified_months", "6")
    crud.set_setting(db, "verified_removal_days", "30")

    pg_engine = create_engine("sqlite:///:memory:")
    postgres_sync.BasePG.metadata.create_all(pg_engine)
    PgSession = sessionmaker(bind=pg_engine)
    pg = PgSession()
    pg.add(postgres_sync.OldPackage(id=11, name="THAI PRO"))
    pg.add(postgres_sync.OldPartner(
        user_id=777,
        chat_id=-1001,
        package_id=11,
        username="stolga11",
        full_name="Stolga",
        activated_at=datetime.now() - timedelta(days=220),
        expires_at=datetime.now() - timedelta(days=10),
    ))
    pg.commit()
    pg.close()
    monkeypatch.setattr(postgres_sync, "SessionLocal_PG", PgSession)

    package = Package(name="THAI PRO", source_pg_id=11)
    db.add(package)
    db.flush()
    partner = Partner(
        package_id=package.id,
        username="@stolga11",
        telegram_id=777,
        start_date=date.today() - timedelta(days=220),
        first_seen_date=date.today() - timedelta(days=220),
        end_date=date.today() - timedelta(days=10),
        is_active=False,
        added_by_admin_id=1,
    )
    db.add(partner)
    db.commit()

    result = postgres_sync.sync_partners_from_pg(db)

    assert result["error"] is None
    assert partner.is_active is True
